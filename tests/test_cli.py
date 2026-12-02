"""CLI flows: setup, unconfigured state, interactive update prefill."""

import json

import pytest
from responses import matchers

from ticketforge import cli, settings
from tests.test_settings import FakeKeyring

APP = "https://tf.test"
API = APP + "/api/tforge"


@pytest.fixture
def answers(monkeypatch):
    """Feed scripted answers to every Prompt.ask / Confirm.ask call, in order."""
    queue = []

    def fake_ask(*args, **kwargs):
        assert queue, f"unexpected prompt: {args[0] if args else kwargs}"
        return queue.pop(0)

    monkeypatch.setattr(cli.Prompt, "ask", fake_ask)
    monkeypatch.setattr(cli.Confirm, "ask", fake_ask)
    yield queue
    assert not queue, f"unused answers: {queue}"


@pytest.fixture
def store(monkeypatch, tmp_path):
    fake = FakeKeyring()
    monkeypatch.setattr(settings, "_keyring", lambda: fake)
    monkeypatch.setenv("TICKETFORGE_CONFIG_DIR", str(tmp_path))
    for var in ("TICKETFORGE_URL", "TICKETFORGE_USERNAME", "TICKETFORGE_PASSWORD"):
        monkeypatch.delenv(var, raising=False)
    return fake


def test_setup_existing_account_verifies_then_saves(api, answers, store):
    api.get(f"{API}/workitems/mine", json={"workitems": [], "pagination": {}})
    answers += [APP, True, "alice", "pw"]
    assert cli.main(["setup"]) == 0
    assert settings.load_connection().auth.password == "pw"
    assert api.calls[0].request.headers["Authorization"].startswith("Basic ")


def test_setup_wrong_password_asks_again_and_saves_nothing_until_valid(api, answers, store):
    api.get(f"{API}/workitems/mine", status=401, json={"err": "unauthorized", "message": "valid basic auth required"})
    api.get(f"{API}/workitems/mine", json={"workitems": [], "pagination": {}})
    answers += [APP, True, "alice", "wrong", True, "alice", "right"]
    assert cli.main(["setup"]) == 0
    assert settings.load_connection().auth.password == "right"


def test_setup_can_register_a_new_account(api, answers, store):
    api.post(f"{API}/user/register", json={"user": {"id": "u1", "username": "newbie"}},
             match=[matchers.json_params_matcher({"username": "newbie", "password": "pw123"})])
    api.get(f"{API}/workitems/mine", json={"workitems": [], "pagination": {}})
    answers += [APP, False, "newbie", "pw123", "pw123"]
    assert cli.main(["setup"]) == 0
    assert "Authorization" not in api.calls[0].request.headers  # registration is unauthenticated
    assert settings.read_config()["username"] == "newbie"


def test_commands_before_setup_point_to_setup(store, capsys):
    assert cli.main(["list"]) == 2
    assert "setup" in capsys.readouterr().err


def test_logout_forgets_credentials(store, answers, api):
    settings.save(APP, "alice", "pw")
    assert cli.main(["logout"]) == 0
    assert store.store == {} and settings.read_config() == {}


def test_interactive_update_uses_current_values_as_defaults(api, answers, store, monkeypatch):
    settings.save(APP, "alice", "pw")
    current = {"workitem": {"ref": "TF-2", "title": "Write docs", "description": "desc", "stage": "review",
                            "dependsOn": ["TF-1"], "customFields": {}, "created": "", "updated": ""}}
    api.get(f"{API}/workitems/mine", json={"workitems": [], "pagination": {}})  # startup connection test
    api.get(f"{API}/workitem/TF-2", json=current)  # prefill
    api.get(f"{API}/workitem/TF-2", json=current)  # update re-reads before merging
    api.put(f"{API}/workitem/TF-2", json=current)

    seen_defaults = {}

    def fake_ask(prompt, default=None, **kw):
        seen_defaults[str(prompt)] = default
        return queue.pop(0)

    # menu "update", ref, then Enter (= default) everywhere except stage; then Enter to continue; then quit
    update_index = str(list(cli.INTEGRATION.actions).index("update") + 1)
    queue = [update_index, "TF-2", "Write docs", "desc", "closed", "TF-1", "", "", "q"]
    monkeypatch.setattr(cli.Prompt, "ask", fake_ask)
    answers.clear()

    assert cli.main([]) == 0
    assert any("Title" in p and d == "Write docs" for p, d in seen_defaults.items())
    assert json.loads(api.calls[-1].request.body)["stage"] == "closed"
    assert json.loads(api.calls[-1].request.body)["description"] == "desc"  # kept


EMPTY_PAGE = {"workitems": [], "pagination": {"limit": 5, "hasMore": False}}
DUP_PAGE = {"workitems": [{"ref": "TF-7", "title": "Rotate keys", "stage": "open", "created": "", "updated": ""}],
            "pagination": {"limit": 5, "hasMore": False}}
NEW = {"workitem": {"ref": "TF-8", "title": "Rotate keys", "stage": "open", "created": ""}}


@pytest.fixture
def logged_in(monkeypatch):
    monkeypatch.setenv("TICKETFORGE_URL", APP)
    monkeypatch.setenv("TICKETFORGE_USERNAME", "alice")
    monkeypatch.setenv("TICKETFORGE_PASSWORD", "pw")


def test_scripted_duplicate_title_needs_flag(api, logged_in, capsys):
    api.get(f"{API}/workitems/mine", json=DUP_PAGE)
    assert cli.main(["create", "--title", "Rotate keys"]) == 2
    assert "--allow-duplicate" in capsys.readouterr().err


def test_scripted_duplicate_title_with_flag_creates(api, logged_in):
    api.post(f"{API}/workitem/publish", json=NEW)
    assert cli.main(["create", "--title", "Rotate keys", "--allow-duplicate"]) == 0


def test_interactive_duplicate_title_asks_and_creates_on_yes(api, logged_in, answers):
    api.get(f"{API}/workitems/mine", json=EMPTY_PAGE)  # startup connection test
    api.get(f"{API}/workitems/mine", json=DUP_PAGE)  # duplicate check
    api.post(f"{API}/workitem/publish", json=NEW)
    create_index = str(list(cli.INTEGRATION.actions).index("create") + 1)
    # menu, title, description, depends on, custom fields, confirm duplicate, Enter to continue, quit
    answers += [create_index, "Rotate keys", "", "", "", True, "", "q"]
    assert cli.main([]) == 0
    assert json.loads(api.calls[-1].request.body) == {"title": "Rotate keys"}


def test_bulk_shortcut_takes_several_refs(api, logged_in):
    for ref in ("TF-1", "TF-2"):
        api.get(f"{API}/workitem/{ref}", json={"workitem": {"ref": ref, "title": "x", "stage": "closed"}})
    assert cli.main(["close", "TF-1", "TF-2"]) == 0


def test_setup_eof_exits_cleanly_not_a_crash(store, monkeypatch, capsys):
    # no saved config + closed stdin: must not print "this is a bug"
    def eof(*a, **k):
        raise EOFError

    monkeypatch.setattr(cli.Prompt, "ask", eof)
    code = cli.main([])
    assert code in (1, 130)
    assert "this is a bug" not in capsys.readouterr().err


def test_help_command_lists_commands(capsys):
    assert cli.main(["help"]) == 0
    out = capsys.readouterr().out
    assert "create" in out and "update" in out and "list" in out


def test_help_command_describes_one_command(capsys):
    assert cli.main(["help", "list"]) == 0
    out = capsys.readouterr().out
    assert "ticketforge list" in out

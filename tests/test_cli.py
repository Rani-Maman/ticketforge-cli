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

"""Extra commands: board, deps (tree + cycle detection), duplicate warnings, stage shortcuts, stats."""

import json
from io import StringIO

import pytest
from rich.console import Console

from ticketforge.errors import ConfirmationRequired, ValidationError
from ticketforge.integrations.ticketforge import ticketforge

API = "https://integrations-assignment-ticketforge.vercel.app/api/tforge"


def page(*tickets, cursor=None):
    return {"workitems": list(tickets), "pagination": {"limit": 5, "hasMore": bool(cursor), "nextCursor": cursor}}


def t(ref, title="T", stage="open", created="2026-12-01T10:00:00Z", depends=None):
    item = {"ref": ref, "title": title, "description": None, "stage": stage, "created": created, "updated": created}
    if depends is not None:
        item["dependsOn"] = depends
    return item


def render_text(renderable) -> str:
    console = Console(file=StringIO(), width=120, color_system=None)
    console.print(renderable)
    return console.file.getvalue()


def sent_json(api, index=-1):
    return json.loads(api.calls[index].request.body)


# ---------------------------------------------------------------- board
def test_board_groups_tickets_by_stage(api, run_action):
    api.get(f"{API}/workitems/mine", json=page(t("TF-3", "c", "review"), t("TF-2", "b"), t("TF-1", "a", "closed")))
    board = run_action(ticketforge, "board")
    assert [x["ref"] for x in board["open"]] == ["TF-2"]
    assert [x["ref"] for x in board["review"]] == ["TF-3"]
    assert board["in_progress"] == [] and [x["ref"] for x in board["closed"]] == ["TF-1"]


def test_board_renders_columns_and_escapes_titles(api, run_action):
    api.get(f"{API}/workitems/mine", json=page(t("TF-1", "[bold]x[/] fix"), t("TF-2", "y", "closed")))
    text = render_text(ticketforge.get("board").renderer(run_action(ticketforge, "board")))
    assert "Open (1)" in text and "Closed (1)" in text and "[bold]x[/] fix" in text


# ---------------------------------------------------------------- deps
def test_deps_builds_tree_and_reports_blockers(api, run_action):
    api.get(f"{API}/workitem/TF-3", json={"workitem": t("TF-3", "deploy", depends=["TF-2", "TF-1"])})
    api.get(f"{API}/workitem/TF-2", json={"workitem": t("TF-2", "tests", "in_progress", depends=["TF-1"])})
    api.get(f"{API}/workitem/TF-1", json={"workitem": t("TF-1", "build", "closed")})
    result = run_action(ticketforge, "deps", ref="TF-3")
    assert [d["ref"] for d in result["tree"]["depends_on"]] == ["TF-2", "TF-1"]
    assert result["blocked_by"] == ["TF-2"]
    assert result["cycles"] == []
    assert len(api.calls) == 3  # TF-1 fetched once although it appears twice


def test_deps_detects_cycles(api, run_action):
    api.get(f"{API}/workitem/TF-1", json={"workitem": t("TF-1", depends=["TF-2"])})
    api.get(f"{API}/workitem/TF-2", json={"workitem": t("TF-2", depends=["TF-1"])})
    result = run_action(ticketforge, "deps", ref="TF-1")
    assert result["cycles"] == [["TF-1", "TF-2", "TF-1"]]
    text = render_text(ticketforge.get("deps").renderer(result))
    assert "cycle" in text.lower() and "TF-1 → TF-2 → TF-1" in text


def test_deps_marks_inaccessible_dependencies(api, run_action):
    api.get(f"{API}/workitem/TF-5", json={"workitem": t("TF-5", depends=["TF-9"])})
    api.get(f"{API}/workitem/TF-9", status=400, json={"err": "forbidden", "message": "you can only view your own"})
    result = run_action(ticketforge, "deps", ref="TF-5")
    assert result["tree"]["depends_on"][0]["error"] == "not accessible"


# ---------------------------------------------------------------- duplicates
def test_create_with_duplicate_title_asks_for_confirmation(api, run_action):
    api.get(f"{API}/workitems/mine", json=page(t("TF-7", "Rotate API keys")))
    with pytest.raises(ConfirmationRequired, match="TF-7") as info:
        run_action(ticketforge, "create", title="  rotate api KEYS ")
    assert info.value.override == {"allow_duplicate": True}


def test_create_duplicate_allowed_when_confirmed(api, run_action):
    api.post(f"{API}/workitem/publish", json={"workitem": t("TF-8", "Rotate API keys")})
    run_action(ticketforge, "create", title="Rotate API keys", allow_duplicate="yes")
    assert sent_json(api) == {"title": "Rotate API keys"}


def test_duplicate_custom_field_gives_helpful_message(api, run_action):
    api.post(f"{API}/custom-fields", status=400, json={
        "err": "duplicate", "message": "a custom field with this name already exists for your account"})
    with pytest.raises(ValidationError, match="already exists.*field-rename"):
        run_action(ticketforge, "field-add", name="priority", label="Priority")


# ---------------------------------------------------------------- stage shortcuts (bulk)
def test_close_moves_several_tickets_and_keeps_other_fields(api, run_action):
    api.get(f"{API}/workitem/TF-1", json={"workitem": {**t("TF-1", "a"), "description": "keep me"}})
    api.put(f"{API}/workitem/TF-1", json={"workitem": t("TF-1", "a", "closed")})
    api.get(f"{API}/workitem/TF-2", json={"workitem": t("TF-2", "b", "closed")})
    rows = run_action(ticketforge, "close", refs="TF-1, tf-2")
    [put] = [c for c in api.calls if c.request.method == "PUT"]  # TF-2 is already closed: no PUT for it
    assert json.loads(put.request.body)["description"] == "keep me"
    assert json.loads(put.request.body)["stage"] == "closed"
    assert rows == [{"ref": "TF-1", "title": "a", "result": "open → closed"},
                    {"ref": "TF-2", "title": "b", "result": "already closed"}]


def test_bulk_continues_after_a_failure(api, run_action):
    api.get(f"{API}/workitem/TF-404", status=400, json={"err": "not_found", "message": "workitem TF-404 does not exist"})
    api.get(f"{API}/workitem/TF-1", json={"workitem": t("TF-1", "a", "open")})
    api.put(f"{API}/workitem/TF-1", json={"workitem": t("TF-1", "a", "in_progress")})
    rows = run_action(ticketforge, "start", refs="TF-404, TF-1")
    assert rows[0]["result"].startswith("✗") and rows[1]["result"] == "open → in_progress"


# ---------------------------------------------------------------- stats
def test_stats_counts_and_highlights(api, run_action):
    api.get(f"{API}/workitems/mine", json=page(
        t("TF-3", "new", "open", created="2026-12-02T10:00:00Z"),
        t("TF-2", "doing", "in_progress", created="2026-12-01T10:00:00Z"),
        t("TF-1", "oldest open", "open", created="2026-11-01T10:00:00Z"),
        t("TF-0", "done", "closed", created="2026-10-01T10:00:00Z")))
    stats = run_action(ticketforge, "stats")
    assert stats["by_stage"] == {"open": 2, "in_progress": 1, "review": 0, "closed": 1}
    assert stats["total"] == 4 and stats["done_percent"] == 25
    assert stats["oldest_open"]["ref"] == "TF-1"
    text = render_text(ticketforge.get("stats").renderer(stats))
    assert "Oldest open" in text and "25%" in text


# ---------------------------------------------------------------- delete (hidden endpoint, found via OPTIONS)
def test_delete_checks_dependents_then_deletes(api, run_action):
    api.get(f"{API}/workitem/TF-5", json={"workitem": t("TF-5", "old idea")})
    api.get(f"{API}/workitems/mine", json=page(t("TF-6"), t("TF-5")))
    api.get(f"{API}/workitem/TF-6", json={"workitem": t("TF-6", depends=["TF-1"])})
    api.delete(f"{API}/workitem/TF-5", json={"message": "workitem TF-5 deleted successfully"})
    result = run_action(ticketforge, "delete", ref="tf-5")
    assert result["ref"] == "TF-5" and result["title"] == "old idea" and result["result"] == "deleted"
    assert api.calls[-1].request.method == "DELETE"


def test_delete_warns_when_other_tickets_depend_on_it(api, run_action):
    api.get(f"{API}/workitem/TF-5", json={"workitem": t("TF-5", "base")})
    api.get(f"{API}/workitems/mine", json=page(t("TF-6"), t("TF-5")))
    api.get(f"{API}/workitem/TF-6", json={"workitem": t("TF-6", depends=["TF-5"])})
    with pytest.raises(ConfirmationRequired, match="TF-6") as info:
        run_action(ticketforge, "delete", ref="TF-5")
    assert info.value.override == {"force": True}
    assert all(c.request.method != "DELETE" for c in api.calls)


def test_delete_forced_skips_the_dependents_scan(api, run_action):
    api.get(f"{API}/workitem/TF-5", json={"workitem": t("TF-5", "base")})
    api.delete(f"{API}/workitem/TF-5", json={"message": "deleted"})
    assert run_action(ticketforge, "delete", ref="TF-5", force="yes")["result"] == "deleted"


def test_delete_missing_ticket_sends_no_delete(api, run_action):
    from ticketforge.errors import NotFoundError
    api.get(f"{API}/workitem/TF-99", status=400,
            json={"err": "not_found", "message": "workitem TF-99 does not exist", "retryable": False})
    with pytest.raises(NotFoundError):
        run_action(ticketforge, "delete", ref="TF-99")


def test_delete_is_marked_destructive():
    assert ticketforge.get("delete").destructive

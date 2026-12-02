"""TicketForge actions, driven against scrubbed real API responses (tests/fixtures)."""

import json
from pathlib import Path

import pytest
from responses import matchers

from ticketforge.errors import NotFoundError, ValidationError
from ticketforge.integrations.ticketforge import short_time, ticketforge

API = "https://integrations-assignment-ticketforge.vercel.app/api/tforge"
FIXTURES = Path(__file__).parent / "fixtures"


def fx(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def sent_json(api, index=-1):
    return json.loads(api.calls[index].request.body)


# ---------------------------------------------------------------- list
def mock_two_pages(api):
    api.get(f"{API}/workitems/mine", json=fx("list_page1.json"), match=[matchers.query_param_matcher({"limit": "5"})])
    api.get(f"{API}/workitems/mine", json=fx("list_page2.json"), match=[
        matchers.query_param_matcher({"limit": "5", "cursor": "2026-12-02T07:02:26.239Z:cursor_id_2"})])


def test_list_follows_cursor_pagination(api, run_action):
    mock_two_pages(api)
    rows = run_action(ticketforge, "list", limit=50)
    assert [r["ref"] for r in rows] == ["TF-3", "TF-2", "TF-1"]
    assert rows[1] == {"ref": "TF-2", "title": "Write docs", "stage": "review", "description": "desc here",
                       "updated": short_time("2026-12-02T07:03:14.562Z")}


def test_list_stops_at_limit_without_fetching_more_pages(api, run_action):
    api.get(f"{API}/workitems/mine", json=fx("list_page1.json"))
    assert [r["ref"] for r in run_action(ticketforge, "list", limit=1)] == ["TF-3"]


def test_list_filters_by_stage(api, run_action):
    mock_two_pages(api)
    assert [r["ref"] for r in run_action(ticketforge, "list", stage="review", limit=50)] == ["TF-2"]


# ---------------------------------------------------------------- show
def test_show_returns_details_and_normalizes_ref(api, run_action):
    api.get(f"{API}/workitem/TF-2", json=fx("workitem_deep.json"), match=[matchers.query_param_matcher({"view": "deep"})])
    t = run_action(ticketforge, "show", ref="tf-2")
    assert t["ref"] == "TF-2" and t["depends_on"] == "TF-1" and t["owner"] == "alice"
    assert t["priority"] == "high"  # custom fields are shown as their own rows


def test_invalid_ref_rejected_before_any_request(api, run_action):
    with pytest.raises(ValidationError, match="TF-123"):
        run_action(ticketforge, "show", ref="hello")


def test_not_found_is_clear(api, run_action):
    api.get(f"{API}/workitem/TF-999", status=400, json=fx("error_not_found.json"))
    with pytest.raises(NotFoundError, match="does not exist"):
        run_action(ticketforge, "show", ref="TF-999")


# ---------------------------------------------------------------- create
def no_existing_tickets(api):  # create checks for duplicate titles first
    api.get(f"{API}/workitems/mine", json={"workitems": [], "pagination": {"limit": 5, "hasMore": False}})


def test_create_minimal_sends_only_title(api, run_action):
    no_existing_tickets(api)
    api.post(f"{API}/workitem/publish", json=fx("create_response.json"))
    result = run_action(ticketforge, "create", title="  New ticket ")
    assert sent_json(api) == {"title": "New ticket"}
    assert result["ref"] == "TF-4"


def test_create_full_parses_dependencies_and_custom_fields(api, run_action):
    no_existing_tickets(api)
    api.post(f"{API}/workitem/publish", json=fx("create_response.json"))
    run_action(ticketforge, "create", title="New ticket", description="Some details",
               depends_on="tf-1, TF-2", custom_fields="priority=high, team = core")
    assert sent_json(api) == {"title": "New ticket", "description": "Some details", "dependsOn": ["TF-1", "TF-2"],
                              "customFields": {"priority": "high", "team": "core"}}


def test_create_rejects_malformed_custom_fields(api, run_action):
    with pytest.raises(ValidationError, match="key=value"):
        run_action(ticketforge, "create", title="x", custom_fields="priority")


# ---------------------------------------------------------------- update (PUT is a full replace!)
def mock_current(api):
    api.get(f"{API}/workitem/TF-2", json=fx("workitem_deep.json"))
    api.put(f"{API}/workitem/TF-2", json=fx("workitem_deep.json"))


def test_update_keeps_fields_the_user_did_not_change(api, run_action):
    mock_current(api)
    run_action(ticketforge, "update", ref="TF-2", stage="closed")
    assert sent_json(api) == {"title": "Write docs", "description": "desc here", "stage": "closed",
                              "dependsOn": ["TF-1"], "customFields": {"priority": "high"}}


def test_update_dash_clears_and_custom_fields_merge(api, run_action):
    mock_current(api)
    run_action(ticketforge, "update", ref="TF-2", description="-", depends_on="-", custom_fields="team=core")
    body = sent_json(api)
    assert body["description"] is None and body["dependsOn"] is None
    assert body["customFields"] == {"priority": "high", "team": "core"}


def test_update_empty_custom_field_value_removes_it(api, run_action):
    mock_current(api)
    run_action(ticketforge, "update", ref="TF-2", custom_fields="priority=")
    assert sent_json(api)["customFields"] == {}


def test_update_reports_what_changed(api, run_action):
    mock_current(api)
    result = run_action(ticketforge, "update", ref="TF-2", stage="closed", title="Write better docs")
    assert result["changed"] == "title, stage"


def test_update_with_no_changes_sends_nothing(api, run_action):
    api.get(f"{API}/workitem/TF-2", json=fx("workitem_deep.json"))
    with pytest.raises(ValidationError, match="Nothing to change"):
        run_action(ticketforge, "update", ref="TF-2", stage="review")  # already review


# ---------------------------------------------------------------- custom fields
def test_fields_list(api, run_action):
    api.get(f"{API}/custom-fields", json=fx("custom_fields.json"))
    assert run_action(ticketforge, "fields") == [{"name": "priority", "label": "Priority", "type": "text"}]


def test_field_add(api, run_action):
    api.post(f"{API}/custom-fields", json={"customField": fx("custom_fields.json")["customFields"][0]})
    run_action(ticketforge, "field-add", name="priority", label="Priority")
    assert sent_json(api) == {"name": "priority", "label": "Priority"}


def test_field_add_validates_name_locally(api, run_action):
    with pytest.raises(ValidationError, match="letters, numbers"):
        run_action(ticketforge, "field-add", name="bad name", label="X")


def test_field_rename_resolves_name_to_id(api, run_action):
    api.get(f"{API}/custom-fields", json=fx("custom_fields.json"))
    api.put(f"{API}/custom-fields/cf_1", json={"customField": {}})
    run_action(ticketforge, "field-rename", name="priority", label="Urgency")
    assert sent_json(api) == {"label": "Urgency"}


def test_field_delete_unknown_name(api, run_action):
    api.get(f"{API}/custom-fields", json=fx("custom_fields.json"))
    with pytest.raises(ValidationError, match="No custom field named 'nope'"):
        run_action(ticketforge, "field-delete", name="nope")


def test_times_are_shown_in_local_time():
    from datetime import datetime

    from ticketforge.integrations.ticketforge import short_time
    expected = datetime.fromisoformat("2026-12-02T07:03:14.562+00:00").astimezone().strftime("%Y-%m-%d %H:%M")
    assert short_time("2026-12-02T07:03:14.562Z") == expected
    assert short_time(None) == "" and short_time("garbage") == "garbage"


def test_parse_refs_deduplicates_preserving_order():
    from ticketforge.integrations.ticketforge import parse_refs
    assert parse_refs("TF-5, TF-5, tf-5, TF-6") == ["TF-5", "TF-6"]

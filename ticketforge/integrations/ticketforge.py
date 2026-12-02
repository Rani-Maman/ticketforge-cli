"""TicketForge actions.

The API is undocumented; it was reverse-engineered from the web app's JavaScript bundles and
verified with curl (see README "API notes"). Key facts that shape this module:

* HTTP Basic auth on every request.
* ``GET /workitems/mine`` is cursor-paginated (``pagination.nextCursor``), max 5 items per page.
* ``PUT /workitem/{ref}`` is a FULL replacement: omitted fields are wiped. ``update`` therefore
  fetches the ticket, merges the user's changes, and sends the complete object.
* Errors are ``{"err": code, "message": ..., "retryable": bool}``, usually with HTTP 400.
"""

from __future__ import annotations

import re
from datetime import datetime
from itertools import islice
from typing import Any
from urllib.parse import quote

from ..actions import Input, Integration
from ..client import ApiClient, cursor_next
from ..errors import ValidationError
from ..settings import DEFAULT_API_ADDRESS

STAGES = ("open", "in_progress", "review", "closed")
PAGE_SIZE = 5  # server maximum
CLEAR = "-"  # typed by the user to clear a field on update
REF_RE = re.compile(r"^[A-Z]+-\d+$")
FIELD_NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")


# ---------------------------------------------------------------- helpers
def normalize_ref(raw: str) -> str:
    ref = raw.strip().upper()
    if not REF_RE.match(ref):
        raise ValidationError(f"{raw!r} is not a ticket reference (expected something like TF-123).")
    return ref


def ref_path(ref: str) -> str:
    return f"/workitem/{quote(normalize_ref(ref), safe='')}"


def parse_refs(raw: str) -> list[str]:
    return [normalize_ref(part) for part in raw.split(",") if part.strip()]


def parse_custom_fields(raw: str) -> dict[str, str]:
    """``"priority=high, team=core"`` -> ``{"priority": "high", "team": "core"}``. ``"key="`` maps to ``""``."""
    fields: dict[str, str] = {}
    for part in (p.strip() for p in raw.split(",")):
        if not part:
            continue
        key, sep, value = part.partition("=")
        key = key.strip()
        if not sep or not key:
            raise ValidationError(f"Custom fields must look like key=value (comma-separated), got {part!r}.")
        fields[key] = value.strip()
    return fields


def short_time(iso: str | None) -> str:
    """API timestamps are UTC (``...Z``); show them in the user's local time."""
    if not iso:
        return ""
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return iso


def format_custom_fields(fields: dict | None) -> str:
    return ", ".join(f"{k}={v}" for k, v in (fields or {}).items())


def ticket_details(t: dict[str, Any]) -> dict[str, Any]:
    details = {
        "ref": t["ref"],
        "title": t["title"],
        "stage": t["stage"],
        "description": t.get("description") or "",
        "depends_on": ", ".join(t.get("dependsOn") or []),
    }
    details.update(t.get("customFields") or {})
    details.update({
        "owner": (t.get("owner") or {}).get("username", ""),
        "created": short_time(t.get("created")),
        "updated": short_time(t.get("updated")),
    })
    return details


def get_ticket(client: ApiClient, ref: str) -> dict[str, Any]:
    return client.get(ref_path(ref), params={"view": "deep"})["workitem"]


def find_field(client: ApiClient, name: str) -> dict[str, Any]:
    for field in client.get("/custom-fields")["customFields"]:
        if field["name"] == name.strip():
            return field
    raise ValidationError(f"No custom field named {name.strip()!r}. Use 'fields' to list them.")


def test_connection(client: ApiClient) -> str:
    client.get("/workitems/mine", params={"limit": 1})
    user = getattr(client.connection.auth, "username", "?")
    return f"Connected to TicketForge as {user}"


ticketforge = Integration(
    name="TicketForge",
    default_api_address=DEFAULT_API_ADDRESS,
    test_connection=test_connection,
)

REF = Input("ref", "Ticket", required=True, placeholder="e.g. TF-12")
TITLE = Input("title", "Title", required=True)
DESCRIPTION = Input("description", "Description", placeholder="optional")
DEPENDS_ON = Input("depends_on", "Depends on", placeholder="comma-separated refs, e.g. TF-1, TF-2")
CUSTOM_FIELDS = Input("custom_fields", "Custom fields", placeholder="key=value, key2=value2")


# ---------------------------------------------------------------- tickets
@ticketforge.action(
    "list", "List my tickets", "Newest first. Pages through the API automatically (5 per request).",
    inputs=(
        Input("stage", "Stage", type="choice", choices=("all",) + STAGES, default="all"),
        Input("limit", "Max tickets", type="number", default=20, min_value=1, max_value=500),
    ),
    columns=("ref", "title", "stage", "description", "updated"),
)
def list_tickets(client: ApiClient, stage: str, limit: int):
    items = client.paginate("/workitems/mine", params={"limit": PAGE_SIZE}, items=lambda body: body["workitems"],
                            next_page=cursor_next("pagination.nextCursor", "cursor"))
    if stage != "all":  # the API has no stage filter, so filter client-side
        items = (t for t in items if t["stage"] == stage)
    return [
        {"ref": t["ref"], "title": t["title"], "stage": t["stage"], "description": t.get("description") or "",
         "updated": short_time(t.get("updated") or t.get("created"))}
        for t in islice(items, limit)
    ]


@ticketforge.action("show", "Show a ticket", "All details of one ticket.", inputs=(REF,))
def show_ticket(client: ApiClient, ref: str):
    return ticket_details(get_ticket(client, ref))


@ticketforge.action(
    "create", "Create a ticket", "New tickets start in stage 'open'.",
    inputs=(TITLE, DESCRIPTION, DEPENDS_ON, CUSTOM_FIELDS),
)
def create_ticket(client: ApiClient, title: str, description: str | None, depends_on: str | None,
                  custom_fields: str | None):
    body: dict[str, Any] = {"title": title.strip()}
    if description and description.strip():
        body["description"] = description.strip()
    if depends_on and parse_refs(depends_on):
        body["dependsOn"] = parse_refs(depends_on)
    if custom_fields:
        fields = {k: v for k, v in parse_custom_fields(custom_fields).items() if v}
        if fields:
            body["customFields"] = fields
    return ticket_details(client.post("/workitem/publish", json=body)["workitem"])


def update_prefill(client: ApiClient, values: dict[str, Any]) -> dict[str, str]:
    """Interactive mode: after the ref is entered, show current values as defaults (Enter keeps them)."""
    t = get_ticket(client, values["ref"])
    return {
        "title": t["title"],
        "description": t.get("description") or "",
        "stage": t["stage"],
        "depends_on": ", ".join(t.get("dependsOn") or []),
        "custom_fields": format_custom_fields(t.get("customFields")),
    }


@ticketforge.action(
    "update", "Update a ticket",
    "Change any field; untouched fields are kept. Type '-' to clear description/dependencies, key= to drop a field.",
    inputs=(
        REF,
        Input("title", "Title", placeholder="leave empty to keep"),
        Input("description", "Description", placeholder="'-' clears"),
        Input("stage", "Stage", type="choice", choices=STAGES),
        Input("depends_on", "Depends on", placeholder="comma-separated refs, '-' clears"),
        Input("custom_fields", "Custom fields", placeholder="key=value merges, key= removes"),
    ),
    prefill=update_prefill,
)
def update_ticket(client: ApiClient, ref: str, title: str | None, description: str | None, stage: str | None,
                  depends_on: str | None, custom_fields: str | None):
    ref = normalize_ref(ref)
    current = get_ticket(client, ref)
    body = {
        "title": current["title"],
        "description": current.get("description"),
        "stage": current["stage"],
        "dependsOn": current.get("dependsOn") or None,
        "customFields": dict(current.get("customFields") or {}),
    }
    if title and title.strip():
        body["title"] = title.strip()
    if description is not None and description.strip():
        body["description"] = None if description.strip() == CLEAR else description.strip()
    if stage:
        body["stage"] = stage
    if depends_on is not None and depends_on.strip():
        body["dependsOn"] = None if depends_on.strip() == CLEAR else (parse_refs(depends_on) or None)
    if custom_fields:
        for key, value in parse_custom_fields(custom_fields).items():
            if value:
                body["customFields"][key] = value
            else:
                body["customFields"].pop(key, None)

    before = {"title": current["title"], "description": current.get("description"), "stage": current["stage"],
              "dependsOn": current.get("dependsOn") or None, "customFields": current.get("customFields") or {}}
    changed = [name for name, key in (("title", "title"), ("description", "description"), ("stage", "stage"),
                                      ("depends_on", "dependsOn"), ("custom_fields", "customFields"))
               if body[key] != before[key]]
    if not changed:
        raise ValidationError(f"Nothing to change: {ref} already has those values.")

    updated = client.put(ref_path(ref), json=body)["workitem"]
    return {"changed": ", ".join(changed), **ticket_details(updated)}


# ---------------------------------------------------------------- custom fields
@ticketforge.action("fields", "List custom fields", "Extra fields you can set on tickets.",
                    columns=("name", "label", "type"))
def list_fields(client: ApiClient):
    return [{"name": f["name"], "label": f["label"], "type": f.get("type", "text")}
            for f in client.get("/custom-fields")["customFields"]]


@ticketforge.action(
    "field-add", "Add a custom field", "Defines a new field that tickets can use.",
    inputs=(Input("name", "Field name", required=True, placeholder="letters, numbers, _ (e.g. priority)"),
            Input("label", "Display label", required=True, placeholder="e.g. Priority")),
)
def add_field(client: ApiClient, name: str, label: str):
    if not FIELD_NAME_RE.match(name.strip()):
        raise ValidationError("Field name may only contain letters, numbers and underscores.")
    field = client.post("/custom-fields", json={"name": name.strip(), "label": label.strip()})["customField"]
    return {"name": field["name"], "label": field["label"], "type": field.get("type", "text")}


@ticketforge.action(
    "field-rename", "Rename a custom field", "Changes the display label (the name stays the same).",
    inputs=(Input("name", "Field name", required=True), Input("label", "New label", required=True)),
)
def rename_field(client: ApiClient, name: str, label: str):
    field = find_field(client, name)
    client.put(f"/custom-fields/{quote(field['id'], safe='')}", json={"label": label.strip()})
    return {"name": field["name"], "label": label.strip()}


@ticketforge.action(
    "field-delete", "Delete a custom field", "Removes the field definition.",
    inputs=(Input("name", "Field name", required=True),),
    destructive=True,
)
def delete_field(client: ApiClient, name: str):
    field = find_field(client, name)
    client.delete(f"/custom-fields/{quote(field['id'], safe='')}")
    return None

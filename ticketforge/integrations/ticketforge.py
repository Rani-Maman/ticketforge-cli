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

from rich.console import Group
from rich.markup import escape
from rich.table import Table
from rich.text import Text
from rich.tree import Tree

from ..actions import Input, Integration
from ..client import ApiClient, cursor_next
from ..errors import ApiError, ConfirmationRequired, ForbiddenError, NotFoundError, ValidationError
from ..settings import DEFAULT_API_ADDRESS

STAGES = ("open", "in_progress", "review", "closed")
PAGE_SIZE = 5  # server maximum
CLEAR = "-"  # typed by the user to clear a field on update
REF_RE = re.compile(r"^[A-Z]+-\d+$")
FIELD_NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")
STAGE_STYLE = {"open": "cyan", "in_progress": "yellow", "review": "magenta", "closed": "green"}
STAGE_LABEL = {"open": "Open", "in_progress": "In progress", "review": "Review", "closed": "Closed"}
MAX_DEPS_NODES = 50  # each node is one request; keeps 'deps' well inside the 50 req/min budget


# ---------------------------------------------------------------- helpers
def normalize_ref(raw: str) -> str:
    ref = raw.strip().upper()
    if not REF_RE.match(ref):
        raise ValidationError(f"{raw!r} is not a ticket reference (expected something like TF-123).")
    return ref


def ref_path(ref: str) -> str:
    return f"/workitem/{quote(normalize_ref(ref), safe='')}"


def parse_refs(raw: str) -> list[str]:
    # de-duplicate (case-insensitively) while keeping the order the user typed
    return list(dict.fromkeys(normalize_ref(part) for part in raw.split(",") if part.strip()))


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


def iter_tickets(client: ApiClient):
    """All my tickets, newest first, fetched lazily page by page (5 per request)."""
    return client.paginate("/workitems/mine", params={"limit": PAGE_SIZE}, items=lambda body: body["workitems"],
                           next_page=cursor_next("pagination.nextCursor", "cursor"))


def full_body(t: dict[str, Any]) -> dict[str, Any]:
    """The complete PUT body for a ticket as it is now (PUT replaces everything, so send everything)."""
    return {
        "title": t["title"],
        "description": t.get("description"),
        "stage": t["stage"],
        "dependsOn": t.get("dependsOn") or None,
        "customFields": dict(t.get("customFields") or {}),
    }


def stage_text(stage: str | None) -> str:
    return f"[{STAGE_STYLE.get(stage or '', 'white')}]{escape(stage or '?')}[/]"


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
    items = iter_tickets(client)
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
    inputs=(TITLE, DESCRIPTION, DEPENDS_ON, CUSTOM_FIELDS,
            Input("allow_duplicate", "Allow a duplicate title", type="boolean", default=False, prompt=False)),
)
def create_ticket(client: ApiClient, title: str, description: str | None, depends_on: str | None,
                  custom_fields: str | None, allow_duplicate: bool = False):
    # 1. validate and build the body first: input mistakes are reported before any request
    body: dict[str, Any] = {"title": title.strip()}
    if description and description.strip():
        body["description"] = description.strip()
    if depends_on and parse_refs(depends_on):
        body["dependsOn"] = parse_refs(depends_on)
    if custom_fields:
        fields = {k: v for k, v in parse_custom_fields(custom_fields).items() if v}
        if fields:
            body["customFields"] = fields

    # 2. the API happily accepts duplicate titles (tickets are identified by ref); warn the user instead
    if not allow_duplicate:
        wanted = body["title"].casefold()
        same = next((t for t in islice(iter_tickets(client), 200) if t["title"].strip().casefold() == wanted), None)
        if same:
            raise ConfirmationRequired(
                f"{same['ref']} already has the title {same['title']!r} ({same['stage']}). "
                "Create another ticket with the same title?", {"allow_duplicate": True})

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
    body = full_body(current)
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
    try:
        field = client.post("/custom-fields", json={"name": name.strip(), "label": label.strip()})["customField"]
    except ApiError as exc:
        if exc.code == "duplicate":
            raise ValidationError(f"A custom field named {name.strip()!r} already exists. Run 'fields' to see it, "
                                  "or 'field-rename' to change its label.") from None
        raise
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


DEPENDENTS_SCAN = 25  # the list endpoint has no dependsOn, so each ticket costs one request


def find_dependents(client: ApiClient, ref: str) -> list[str]:
    """My newest tickets that depend on ``ref`` (the API strips those links silently on delete)."""
    found = []
    for item in islice((t for t in iter_tickets(client) if t["ref"] != ref), DEPENDENTS_SCAN):
        if ref in (get_ticket(client, item["ref"]).get("dependsOn") or []):
            found.append(item["ref"])
    return found


@ticketforge.action(
    "delete", "Delete a ticket",
    "Permanently deletes one of your tickets. Not in the web app; the API allows it.",
    inputs=(REF, Input("force", "Delete even if other tickets depend on it", type="boolean", default=False,
                       prompt=False)),
    destructive=True,
)
def delete_ticket(client: ApiClient, ref: str, force: bool = False):
    ref = normalize_ref(ref)
    ticket = get_ticket(client, ref)  # clean not_found / forbidden before anything else
    if not force:
        dependents = find_dependents(client, ref)
        if dependents:
            raise ConfirmationRequired(
                f"{', '.join(dependents)} {'depends' if len(dependents) == 1 else 'depend'} on {ref}; "
                f"deleting it removes that link. Delete anyway?",
                {"force": True})
    client.delete(ref_path(ref))
    return {"ref": ref, "title": ticket["title"], "result": "deleted"}


# ---------------------------------------------------------------- board
def render_board(board: dict[str, list]) -> Table:
    table = Table(expand=True, title="Ticket board", title_style="bold")
    for stage in STAGES:
        table.add_column(f"{STAGE_LABEL[stage]} ({len(board[stage])})", header_style=f"bold {STAGE_STYLE[stage]}",
                         ratio=1, overflow="fold")
    for i in range(max((len(v) for v in board.values()), default=0)):
        table.add_row(*(f"[bold {STAGE_STYLE[s]}]{escape(board[s][i]['ref'])}[/] {escape(board[s][i]['title'])}"
                        if i < len(board[s]) else "" for s in STAGES))
    return table


@ticketforge.action(
    "board", "Board view", "Your tickets as a kanban board, one column per stage.",
    inputs=(Input("limit", "Max tickets", type="number", default=100, min_value=1, max_value=500),),
    renderer=render_board,
)
def board(client: ApiClient, limit: int):
    columns: dict[str, list] = {stage: [] for stage in STAGES}
    for t in islice(iter_tickets(client), limit):
        columns.setdefault(t["stage"], []).append({"ref": t["ref"], "title": t["title"]})
    return columns


# ---------------------------------------------------------------- dependency tree
def render_deps(result: dict[str, Any]) -> Group:
    def label(node: dict[str, Any]) -> str:
        ref = escape(node["ref"])
        if node.get("cycle"):
            return f"[bold red]↻ {ref}[/] [red](cycle)[/]"
        if node.get("error"):
            return f"[dim]{ref} ({escape(node['error'])})[/]"
        return f"[bold]{ref}[/] {escape(node.get('title', ''))} {stage_text(node.get('stage'))}"

    def add(branch: Tree, node: dict[str, Any]) -> None:
        for child in node.get("depends_on", []):
            add(branch.add(label(child)), child)

    root = result["tree"]
    tree = Tree(label(root), guide_style="dim")
    add(tree, root)
    notes = []
    for cycle in result["cycles"]:
        notes.append(Text.from_markup(f"[bold red]⚠ Dependency cycle:[/] {escape(' → '.join(cycle))}"))
    if result["blocked_by"]:
        notes.append(Text.from_markup(f"[yellow]⛔ Blocked by:[/] {escape(', '.join(result['blocked_by']))}"))
    elif root.get("depends_on"):
        notes.append(Text.from_markup("[green]✓ All direct dependencies are closed[/]"))
    else:
        notes.append(Text.from_markup("[dim]No dependencies[/]"))
    return Group(tree, *notes)


@ticketforge.action(
    "deps", "Dependency tree", "What a ticket depends on (recursively), with blockers and cycle detection.",
    inputs=(REF,), renderer=render_deps,
)
def deps(client: ApiClient, ref: str):
    ref = normalize_ref(ref)
    cache: dict[str, dict[str, Any]] = {}
    cycles: list[list[str]] = []

    def fetch(r: str) -> dict[str, Any]:
        if r not in cache:
            if len(cache) >= MAX_DEPS_NODES:
                cache[r] = {"ref": r, "error": "not loaded: tree too large"}
            else:
                try:
                    cache[r] = get_ticket(client, r)
                except ForbiddenError:
                    cache[r] = {"ref": r, "error": "not accessible"}
                except NotFoundError:
                    cache[r] = {"ref": r, "error": "not found"}
        return cache[r]

    def build(r: str, path: list[str]) -> dict[str, Any]:
        t = fetch(r)
        if "error" in t:
            return {"ref": r, "error": t["error"]}
        node: dict[str, Any] = {"ref": r, "title": t.get("title", ""), "stage": t.get("stage")}
        children = []
        for dep in t.get("dependsOn") or []:
            if dep in path:  # walking back into the current path = a cycle
                cycle = path[path.index(dep):] + [dep]
                if cycle not in cycles:
                    cycles.append(cycle)
                children.append({"ref": dep, "cycle": True})
            else:
                children.append(build(dep, path + [dep]))
        node["depends_on"] = children
        return node

    tree = build(ref, [ref])
    blocked_by = [c["ref"] for c in tree.get("depends_on", [])
                  if not c.get("cycle") and not c.get("error") and c.get("stage") != "closed"]
    return {"tree": tree, "cycles": cycles, "blocked_by": blocked_by}


# ---------------------------------------------------------------- stage shortcuts (bulk)
def move_tickets(client: ApiClient, refs: str, stage: str) -> list[dict[str, str]]:
    wanted = list(dict.fromkeys(parse_refs(refs)))  # de-duplicate, keep order
    if not wanted:
        raise ValidationError("Give at least one ticket, e.g. TF-12 or 'TF-1, TF-2'.")
    rows = []
    for ref in wanted:
        try:
            current = get_ticket(client, ref)
            if current["stage"] == stage:
                rows.append({"ref": ref, "title": current["title"], "result": f"already {stage}"})
                continue
            body = full_body(current)
            body["stage"] = stage
            client.put(ref_path(ref), json=body)
            rows.append({"ref": ref, "title": current["title"], "result": f"{current['stage']} → {stage}"})
        except ApiError as exc:  # keep going: one bad ref shouldn't stop the rest
            rows.append({"ref": ref, "title": "", "result": f"✗ {exc}"})
    return rows


def _register_shortcut(name: str, stage: str, verb: str) -> None:
    @ticketforge.action(
        name, f"{verb} tickets", f"Move one or more tickets to '{stage}' (other fields are kept).",
        inputs=(Input("refs", "Tickets", required=True, placeholder="e.g. TF-12 or TF-1, TF-2"),),
        columns=("ref", "title", "result"),
    )
    def _shortcut(client: ApiClient, refs: str):
        return move_tickets(client, refs, stage)


for _name, _stage, _verb in (("start", "in_progress", "Start"), ("review", "review", "Send to review"),
                             ("close", "closed", "Close"), ("reopen", "open", "Reopen")):
    _register_shortcut(_name, _stage, _verb)


# ---------------------------------------------------------------- stats
def render_stats(stats: dict[str, Any]) -> Group:
    table = Table(box=None, show_header=False, padding=(0, 2), title="Ticket stats", title_style="bold")
    table.add_column(justify="right")
    table.add_column(justify="right")
    table.add_column()
    top = max(stats["by_stage"].values(), default=0) or 1
    for stage, count in stats["by_stage"].items():
        bar = "█" * max(1 if count else 0, round(30 * count / top))
        table.add_row(STAGE_LABEL.get(stage, stage), str(count), f"[{STAGE_STYLE.get(stage, 'white')}]{bar}[/]")
    lines: list[Any] = [table, Text.from_markup(
        f"[bold]Done:[/] {stats['done_percent']}% ({stats['by_stage'].get('closed', 0)} of {stats['total']} closed)")]
    if stats.get("oldest_open"):
        o = stats["oldest_open"]
        lines.append(Text.from_markup(f"[bold]Oldest open:[/] {escape(o['ref'])} {escape(o['title'])} "
                                      f"({o['age_days']} days, {escape(o['stage'])})"))
    if stats.get("last_updated"):
        u = stats["last_updated"]
        lines.append(Text.from_markup(f"[bold]Last updated:[/] {escape(u['ref'])} {escape(u['title'])} "
                                      f"({escape(u['updated'])})"))
    return Group(*lines)


@ticketforge.action(
    "stats", "Statistics", "Counts per stage, progress, oldest open ticket.",
    inputs=(Input("limit", "Max tickets", type="number", default=500, min_value=1, max_value=1000),),
    renderer=render_stats,
)
def stats(client: ApiClient, limit: int):
    tickets = list(islice(iter_tickets(client), limit))
    by_stage = {stage: 0 for stage in STAGES}
    for t in tickets:
        by_stage[t["stage"]] = by_stage.get(t["stage"], 0) + 1
    total = len(tickets)
    not_closed = [t for t in tickets if t["stage"] != "closed"]
    result: dict[str, Any] = {
        "total": total,
        "by_stage": by_stage,
        "done_percent": round(100 * by_stage.get("closed", 0) / total) if total else 0,
        "oldest_open": None,
        "last_updated": None,
    }
    if not_closed:
        o = min(not_closed, key=lambda t: t["created"])
        created = datetime.fromisoformat(o["created"].replace("Z", "+00:00"))
        result["oldest_open"] = {"ref": o["ref"], "title": o["title"], "stage": o["stage"],
                                 "age_days": (datetime.now(created.tzinfo) - created).days}
    if tickets:
        u = max(tickets, key=lambda t: t.get("updated") or t["created"])
        result["last_updated"] = {"ref": u["ref"], "title": u["title"],
                                  "updated": short_time(u.get("updated") or u["created"])}
    return result

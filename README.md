# TicketForge CLI

Manage [TicketForge](https://integrations-assignment-ticketforge.vercel.app) tickets from your terminal: set up a connection, then create, list, view and update tickets and manage custom fields. Use the interactive menu or one-shot commands for scripting.

TicketForge has no public API docs. The API was reverse-engineered from the web app; see [API notes](#api-notes-reverse-engineering).

![TicketForge board view](docs/screenshots/02_board.png)

## Features

- **Setup**: connect with an existing account or **register a new one** from the terminal. Credentials are verified before they're saved, and the password is stored in the **OS credential store**, never in a file.
- **Tickets**: `list` (automatic pagination, stage filter), `show`, `create`, `update`.
  - `update` changes **only what you change**. The API's PUT replaces the whole ticket, so the CLI fetches the ticket, merges your edits and sends the complete object.
  - In the interactive menu, every prompt shows the current value: press Enter to keep it.
- **Delete**: `delete TF-12` uses an endpoint the web app never calls (found by asking the server which methods it allows). It asks for confirmation and warns first if other tickets depend on the ticket, because the API silently strips those links.
- **Custom fields**: `fields`, `field-add`, `field-rename`, `field-delete`, and setting values on tickets.
- **Views**:
  - `board`: a kanban board with one column per stage.
  - `deps TF-12`: a dependency tree that shows open blockers and **detects cycles**. The API accepts A → B → A.
  - `stats`: counts per stage, % done, oldest open ticket.
- **Shortcuts**: `start` / `review` / `close` / `reopen` move one or many tickets at once (`close TF-1 TF-2 TF-3`) and keep every other field. One bad ref doesn't stop the rest.
- **Duplicate protection**: the API accepts duplicate ticket titles, so `create` warns when one already exists and asks before creating another. A duplicate custom-field name gets a clear message that says what to do instead.
- **Two modes**: an interactive menu, plus subcommands for scripts. `--json` gives raw output for piping into `jq`.
- **Resilient**: rate limits (50 requests/minute) are handled by waiting the `Retry-After` time, with a countdown on screen. Network errors and 5xx responses are retried for safe (idempotent) requests. Every request has a timeout.
- **Clear errors**: TicketForge returns HTTP 400 for almost everything, so errors are mapped by the API's error code (`not_found`, `forbidden`, ...). The message says what to do, not just what failed.
- **Observability**: a structured JSON-lines log of every request and action, with no secrets.
- **Tested**: 104 tests, test-first, using scrubbed real API responses.

## Installation

Requires Python 3.10+ (developed on 3.12).

```bash
git clone https://github.com/Rani-Maman/ticketforge-cli.git && cd ticketforge-cli
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

## Setup

```bash
python -m ticketforge setup
```

```
Press Enter at a prompt to accept the value shown in (parentheses).

TicketForge URL (https://integrations-assignment-ticketforge.vercel.app):
Do you already have a TicketForge account? [y/n] (y): n
Username: alice
Password:
Repeat password:
✓ Account alice created
✓ Connected as alice.
  Config (URL + username): C:\Users\alice\.ticketforge\config.json
  Password: OS credential store (Credential Manager on Windows), not in any file
```

- Paste the URL you see in the browser; the CLI adds the API path itself. Plain HTTP is refused, because credentials are sent with every request.
- A wrong password is re-asked. Nothing is saved until the credentials work.
- `config.json` holds only the URL and username. The password goes to Windows Credential Manager, macOS Keychain, or the Linux Secret Service.
- Running `python -m ticketforge` without setup starts the setup flow automatically.
- **CI or no keyring?** Skip setup and set `TICKETFORGE_USERNAME`, `TICKETFORGE_PASSWORD` and optionally `TICKETFORGE_URL`. These override saved settings.
- `python -m ticketforge logout` removes everything.

## Usage

### Interactive

```bash
python -m ticketforge
```

Pick an action by number or name. Required inputs are re-asked until valid, defaults are shown in (parentheses) and Enter accepts them, Ctrl+C cancels the current step, and `q` quits. Results can be saved as JSON.

### Commands

```bash
python -m ticketforge list                                   # newest first, 20 by default
python -m ticketforge list --stage in_progress --limit 50    # stages: open | in_progress | review | closed
python -m ticketforge show TF-885

python -m ticketforge create --title "Rotate API keys"
python -m ticketforge create --title "Set up CI" --description "lint + tests" \
                             --depends-on "TF-881, TF-882" --custom-fields "priority=high"

python -m ticketforge update TF-885 --stage review           # only the stage changes
python -m ticketforge update TF-885 --title "New title" --description -   # '-' clears the description
python -m ticketforge update TF-885 --custom-fields "priority=low, team=sec"   # merged; 'priority=' removes it

python -m ticketforge delete TF-885 --yes                    # warns and stops if other tickets depend on it
python -m ticketforge delete TF-885 --yes --force            # delete anyway; the API removes those links

python -m ticketforge fields
python -m ticketforge field-add --name priority --label Priority
python -m ticketforge field-rename --name priority --label Urgency
python -m ticketforge field-delete --name priority --yes     # write actions that delete need --yes

python -m ticketforge list --json | jq -r '.[] | select(.stage=="open") | .ref'
python -m ticketforge help                                   # all commands at a glance
python -m ticketforge help update                            # or '<command> --help' for one command
```

### Views and shortcuts

```bash
python -m ticketforge board                  # kanban: Open | In progress | Review | Closed
python -m ticketforge deps TF-892            # dependency tree, blockers, cycles
python -m ticketforge stats                  # counts per stage, % done, oldest open

python -m ticketforge start TF-886           # → in_progress
python -m ticketforge review TF-886 TF-887   # → review (several at once)
python -m ticketforge close TF-886 TF-887    # → closed
python -m ticketforge reopen TF-886          # → open

python -m ticketforge create --title "Rotate API keys"                    # warns if the title already exists
python -m ticketforge create --title "Rotate API keys" --allow-duplicate  # create it anyway
```

Example output, from real runs:

```
$ ticketforge deps TF-881
TF-881 First ticket (renamed) in_progress
└── TF-882 Second review
    └── ↻ TF-881 (cycle)
⚠ Dependency cycle: TF-881 → TF-882 → TF-881
⛔ Blocked by: TF-882

$ ticketforge close TF-886 TF-887 TF-99999
┌──────────┬───────────────────┬───────────────────────────────────────────────┐
│ Ref      │ Title             │ Result                                        │
├──────────┼───────────────────┼───────────────────────────────────────────────┤
│ TF-886   │ Rotate API keys   │ open → closed                                 │
│ TF-887   │ Add audit logging │ open → closed                                 │
│ TF-99999 │                   │ ✗ Not found. workitem TF-99999 does not exist │
└──────────┴───────────────────┴───────────────────────────────────────────────┘

$ ticketforge create --title "rotate api keys"
✗ TF-886 already has the title 'Rotate API keys' (closed). Create another ticket with the same title?
  Pass --allow-duplicate to do it anyway.
```

Exit codes: `0` success, `1` API or network error, `2` invalid input or not configured, `130` interrupted.

## API notes (reverse engineering)

**How:** I downloaded the web app's Next.js JavaScript bundles and read every `fetch()` call, page by page: `/login`, `/register`, `/dashboard`, `/ticket/[ref]`. Then I confirmed each endpoint's real behaviour with `curl`: response shapes, validation, error codes, limits. This also found endpoints that are easy to miss in the UI, such as custom-field management. Finally I sent `OPTIONS` requests to ask the server which methods each path allows, which revealed a ticket `DELETE` that the web app never uses.

Base URL: `https://integrations-assignment-ticketforge.vercel.app/api/tforge`. Auth: **HTTP Basic** on every request.

| Method | Path | Body / params | Notes |
|---|---|---|---|
| POST | `/user/register` | `{username, password}` | no auth; `user_exists` if taken |
| GET | `/workitems/mine` | `?limit=&cursor=` | `{workitems, pagination:{limit, hasMore, nextCursor}}`; **max 5 per page**; only your own tickets |
| POST | `/workitem/publish` | `{title, description?, dependsOn?, customFields?}` | stage is always `open` on create |
| GET | `/workitem/{ref}` | `?view=deep` | `deep` adds `owner`; other users' tickets → `forbidden` |
| PUT | `/workitem/{ref}` | `{title, description, stage, dependsOn, customFields}` | **full replacement**: omitted fields are wiped |
| DELETE | `/workitem/{ref}` | | **not used by the web app**; owner only (`forbidden` otherwise) |
| GET / POST | `/custom-fields` | `{name, label}` | name `[A-Za-z0-9_]+`, unique per user |
| PUT / DELETE | `/custom-fields/{id}` | `{label}` | |

Behaviour that shaped the client:
- **Errors** look like `{"err": "<code>", "message": "...", "retryable": bool}` and are almost always **HTTP 400**, even `not_found` and `forbidden`. Only `unauthorized` (401) and `rate_limit_exceeded` (429) use their own status codes. The client maps errors by code.
- **Rate limit:** 50 requests per 60 s per user. `X-Ratelimit-Limit` and `X-Ratelimit-Remaining` headers, plus `X-Ratelimit-Reset` as an ISO timestamp. A 429 includes `Retry-After` in seconds.
- **Pagination:** the cursor is `"<created ISO>:<id>"`. Page sizes above 5 silently fall back to 5.
- **Validation:** title required; stage must be one of `open`, `in_progress`, `review`, `closed`; dependencies must exist and can't include the ticket itself; custom fields must be defined before use.
- **Duplicates:** ticket titles may repeat, because tickets are identified by `ref`. Custom-field names must be unique per user: a repeat returns `400 {"err": "duplicate"}`, which the web app only shows as small red text at the bottom of the form.
- **Dependency cycles** are accepted: A can depend on B while B depends on A.
- **Delete side effects:** deleting a ticket silently removes it from other tickets' `dependsOn`, and its number can be reused: after deleting the newest ticket, the next new one gets the same ref.

## Design

```
ticketforge/
  integrations/ticketforge.py   the TicketForge actions: the only file that knows this API
  client.py        HTTP: timeouts, retries/backoff, rate limits, error mapping, cursor pagination, request metrics
  actions.py       declarative actions with typed inputs: one definition drives prompts, flags, validation, help
  settings.py      setup storage: config file + OS keyring, env overrides
  cli.py           interactive menu, generated subcommands, setup flow, rendering
  connection.py    API address + auth; credentials are only ever sent to that host
  observability.py JSON-lines logging
```

A few decisions I made and why:

- **Actions are data.** Each action declares its inputs (type, required, default, choices). I generate the interactive prompts, the `--flags`, validation and `--help` from that one definition, so they can't drift apart, and adding an endpoint takes a single decorated function.
- **Safe updates.** Since PUT replaces the whole ticket, I made `update` fetch, merge, then PUT. It reports which fields changed and sends nothing if nothing changed, so I never wipe a field the user didn't touch.
- **Validate before the network.** I check ticket refs, stages, numbers and custom-field syntax locally, so typos get an instant, specific message instead of a round-trip.
- **Data and views are separate.** I had `board`, `deps` and `stats` return plain data and attach an optional renderer for their view (columns, tree, bars), so `--json` gives scripts the same information.
- **One confirmation mechanism for both modes.** When an action needs a "yes" (such as a duplicate title), it raises `ConfirmationRequired`. The interactive menu asks and runs it again; scripted mode exits with a message naming the flag that says yes (`--allow-duplicate`).

## Rate limits & pagination

- `list` follows `nextCursor` until it has `--limit` tickets, and never fetches a page it doesn't need. One request returns at most 5 tickets, so `--limit 20` costs about 4 requests of the 50 per minute.
- **Request cost of each command:**
  - `board` and `stats`: one request per 5 tickets.
  - `deps`: one per ticket in the tree, each fetched once, capped at 50.
  - `start` / `close` and the other shortcuts: two per ticket (read, then save).
  - `create`: also scans up to 200 existing titles for duplicates.
  - `delete`: reads up to 25 of your other tickets to find dependents (skipped with `--force`).

  Big runs will hit the limit; the client then waits instead of failing.
- On a 429 the client waits the `Retry-After` time (up to 60 s) and retries; the spinner shows the countdown. A longer wait is reported instead of hanging. A warning is shown when 10% or less of the budget is left.
- Real run (18 back-to-back `list` commands, 55 requests): the warning fired at 5, 4 and 1 remaining. Then a 429 arrived, the client waited 7 s and continued, and all 18 commands succeeded. Excerpt from `logs/ticketforge.log`:

```json
{"level": "WARNING", "msg": "API rate limit nearly used up: 1 of 50 requests left", "event": "ratelimit_low", "ratelimit_reset": "2026-12-02T07:14:12.021Z"}
{"level": "INFO", "msg": "GET https://…/api/tforge/workitems/mine -> 429 (387 ms)", "event": "http_request", "status": 429, "ratelimit_remaining": "0"}
{"level": "INFO", "msg": "rate limited; retrying in 7.0s", "event": "retry", "delay_s": 7.0}
```

## Security considerations

- The password is kept in the OS credential store, never in a plain file, a CLI flag (flags end up in shell history) or a log.
- HTTPS is enforced, and TLS verification is always on.
- Credentials are only sent to the configured API host. A pagination link to another host is refused.
- User input goes through URL encoding (refs are validated, path segments are quoted). Query values are passed as parameters.
- API data is treated as untrusted: it's escaped before printing, so text like `[link=…]` can't spoof or crash the terminal output.
- Write actions are never retried automatically (avoids duplicate tickets). Deleting a custom field asks for confirmation (`--yes` in scripts).

### Security testing I ran against the API

Since the brief invites reverse engineering, I also probed the API the way I'd test any integration target, **non-destructively** (no data-destroying payloads, no floods, and authorization tested with two of my **own** accounts so no other user's data was touched). The API held up well:

| Check | Result |
|---|---|
| Authorization / IDOR: one account reading, updating, deleting, or depending on another's ticket | Blocked (`forbidden`) in every case; a user's list only returns their own tickets |
| Auth coverage: every endpoint with missing, malformed, or wrong-scheme credentials | `401` every time |
| Mass assignment: `owner`, `id`, `ref`, `isAdmin`, `stage` sent on create | Ignored; the server assigns its own `ref` and starts tickets `open` |
| Injection in `ref` path, `limit`, and `cursor`, and SQL/HTML-ish strings stored as data | Treated as literal values / clean validation errors; stored strings return verbatim, so the data layer is parameterized |

The client follows the same practices: it only ever sends known fields (so it offers no mass-assignment surface), URL-encodes path segments, enforces HTTPS, and escapes all API data before display.

## Logging

Every run appends structured JSON lines to `logs/ticketforge.log`. The file rotates at 1 MB. Change the location with `--log-file PATH` or `LOG_FILE`; set either to `none` to turn it off. Add `-v` to also see the events in the terminal.

- **Events:** `session_started`, `http_request` (method, URL, status, duration, attempt, rate-limit remaining), `retry`, `ratelimit_low`, `api_deprecation`, `action_completed` (outcome, error type, duration, result count), `response_shape_mismatch`, `unhandled_error`.
- **Never logged:** passwords, request or response bodies, or input values.
- A `run_id` groups each session's events.

```bash
jq -c 'select(.event=="http_request" and .status>=400)' logs/ticketforge.log
```

## Tests

```bash
pytest -q
```

104 tests, with HTTP mocked using `responses`, so no network is needed. They cover:
- **Actions**, against scrubbed real responses: pagination and limits, update merge semantics, clearing fields, custom fields, validation.
- **The HTTP client:** retries, `Retry-After` and the ISO reset header, error-code mapping, the host allowlist.
- **Setup:** existing account, wrong password, registration, and the keyring with env overrides.
- **The interactive flows:** update with prefilled values, and the duplicate-title confirmation.
- **Extras:** board grouping, dependency tree with cycles and blockers, bulk shortcuts with partial failure, stats.
- **Security and logging behaviour.**

Built test-first: each feature's tests were written and seen failing before the code. The git history shows the steps.

## Evidence

All images below are screenshots of **real runs against the live API**, not mock-ups. Full-size files are in **[docs/screenshots/](docs/screenshots/)**.

Setup: the password is typed hidden, checked live, and stored in the OS credential store.

![setup](docs/screenshots/09_setup.png)

Interactive mode (`python -m ticketforge` with no command): one session, every action in a menu.

![interactive menu](docs/screenshots/08_menu.png)

Scripted mode, one command per run:

| | |
|---|---|
| ![list](docs/screenshots/01_list.png) | ![board](docs/screenshots/02_board.png) |
| `list`: paginated table | `board`: kanban by stage |
| ![deps](docs/screenshots/04_deps.png) | ![stats](docs/screenshots/06_stats.png) |
| `deps`: tree + cycle detection + blockers | `stats`: counts, progress, oldest open |
| ![shortcuts](docs/screenshots/05_shortcuts.png) | ![errors](docs/screenshots/07_errors.png) |
| `close`: bulk, with one failure | duplicate-title and not-found handling |
| ![update](docs/screenshots/03_update.png) | |
| `update`: only the stage changes, dependency kept | |

The rate-limit handling is shown with a real log excerpt under [Rate limits & pagination](#rate-limits--pagination).

## Assumptions & limitations

- **"Setup" covers both** logging in and creating an account, since the app supports both.
- **Only your own tickets** are listed and viewable, because the API scopes everything to the logged-in user.
- **No server-side filters were found** (stage, search), so the stage filter runs on the client after paging through results.
- **Possible lost update:** two people editing the same ticket at once could overwrite each other. The API has no ETags or versions, so the CLI can't detect this.
- **Dependency cycles** (A depends on B, B depends on A) are accepted by the API. `deps` detects and reports them, but `create` and `update` don't block them.
- **The duplicate-title check** looks at your newest 200 tickets. An older duplicate isn't detected.
- **Bulk shortcuts aren't atomic:** each ticket is updated on its own, and the result table shows which succeeded.
- **Ticket numbers are reused** after a delete (server behaviour), so a ref saved somewhere else could later point at a different ticket.
- **The dependents check** before `delete` looks at your newest 25 tickets. An older dependent isn't detected, and the API will still remove its link.
- **Cursor format:** the CLI passes the API's cursor through unchanged and doesn't rely on its internal format.
- **Retry policy:** the API's `retryable` flag is logged, but retries follow HTTP semantics (429/5xx on safe methods). The flag is `true` even for a malformed-JSON 400, which retrying wouldn't fix.

## AI disclosure

Yes, I used an AI coding assistant (Claude Code) as a pair programmer on this assignment, and I'm glad to walk through any part of it.

I used it to work faster: to scaffold from a REST-integration template I'd prepared, to help write tests and implementation code as I went test-first, to speed up reading the web app's JavaScript bundles while mapping the API, and to help draft this README. The direction and the decisions are mine: the architecture, the choices I explain under [Design](#design) (keyring-backed setup, fetch-merge-PUT updates, mapping errors by the API's error code, one generated subcommand per action, which extra commands to add), the review of every change, and verifying each feature against the live API.

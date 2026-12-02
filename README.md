# TicketForge CLI

Manage [TicketForge](https://integrations-assignment-ticketforge.vercel.app) tickets from your terminal: set up a connection, then create, list, view and update tickets and manage custom fields. Use the interactive menu or one-shot commands for scripting.

TicketForge has no public API docs. The API was reverse-engineered from the web app; see [API notes](#api-notes-reverse-engineering).

![Listing and updating tickets](docs/demo-commands.svg)

## Features

- **Setup**: connect with an existing account or **register a new one** from the terminal. Credentials are verified before they're saved, and the password is stored in the **OS credential store**, never in a file.
- **Tickets**: `list` (automatic pagination, stage filter), `show`, `create`, `update`.
  - `update` changes **only what you change**. The API's PUT replaces the whole ticket, so the CLI fetches the ticket, merges your edits and sends the complete object.
  - In the interactive menu, every prompt shows the current value: press Enter to keep it.
- **Custom fields**: `fields`, `field-add`, `field-rename`, `field-delete`, and setting values on tickets.
- **Two modes**: an interactive menu, plus subcommands for scripts. `--json` gives raw output for piping into `jq`.
- **Resilient**: rate limits (50 requests/minute) are handled by waiting the `Retry-After` time, with a countdown on screen. Network errors and 5xx responses are retried for safe (idempotent) requests. Every request has a timeout.
- **Clear errors**: TicketForge returns HTTP 400 for almost everything, so errors are mapped by the API's error code (`not_found`, `forbidden`, ...). The message says what to do, not just what failed.
- **Observability**: a structured JSON-lines log of every request and action, with no secrets.
- **Tested**: 79 tests, test-first, using scrubbed real API responses.

## Installation

Requires Python 3.10+ (developed on 3.12).

```bash
git clone <this repo> && cd ticketforge-cli
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

## Setup

```bash
python -m ticketforge setup
```

```
TicketForge URL (https://integrations-assignment-ticketforge.vercel.app):
Do you already have a TicketForge account? [y/n] (y): n
Username: alice
Password:
Repeat password:
✓ Account alice created
✓ Connected as alice. Settings saved to C:\Users\alice\.ticketforge\config.json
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

Pick an action by number or name. Required inputs are re-asked until valid, defaults are shown in brackets, Ctrl+C cancels the current step, and `q` quits. Results can be saved as JSON.

![Interactive update with current values as defaults](docs/demo-interactive.svg)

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

python -m ticketforge fields
python -m ticketforge field-add --name priority --label Priority
python -m ticketforge field-rename --name priority --label Urgency
python -m ticketforge field-delete --name priority --yes     # write actions that delete need --yes

python -m ticketforge list --json | jq -r '.[] | select(.stage=="open") | .ref'
python -m ticketforge <command> --help                       # options for any command
```

Exit codes: `0` success, `1` API or network error, `2` invalid input or not configured, `130` interrupted.

## API notes (reverse engineering)

**How:** I downloaded the web app's Next.js JavaScript bundles and read every `fetch()` call, page by page: `/login`, `/register`, `/dashboard`, `/ticket/[ref]`. Then I confirmed each endpoint's real behaviour with `curl`: response shapes, validation, error codes, limits. This also found endpoints that are easy to miss in the UI, such as custom-field management.

Base URL: `https://integrations-assignment-ticketforge.vercel.app/api/tforge`. Auth: **HTTP Basic** on every request.

| Method | Path | Body / params | Notes |
|---|---|---|---|
| POST | `/user/register` | `{username, password}` | no auth; `user_exists` if taken |
| GET | `/workitems/mine` | `?limit=&cursor=` | `{workitems, pagination:{limit, hasMore, nextCursor}}`; **max 5 per page**; only your own tickets |
| POST | `/workitem/publish` | `{title, description?, dependsOn?, customFields?}` | stage is always `open` on create |
| GET | `/workitem/{ref}` | `?view=deep` | `deep` adds `owner`; other users' tickets → `forbidden` |
| PUT | `/workitem/{ref}` | `{title, description, stage, dependsOn, customFields}` | **full replacement**: omitted fields are wiped |
| GET / POST | `/custom-fields` | `{name, label}` | name `[A-Za-z0-9_]+`, unique per user |
| PUT / DELETE | `/custom-fields/{id}` | `{label}` | |

Behaviour that shaped the client:
- **Errors** look like `{"err": "<code>", "message": "...", "retryable": bool}` and are almost always **HTTP 400**, even `not_found` and `forbidden`. Only `unauthorized` (401) and `rate_limit_exceeded` (429) use their own status codes. The client maps errors by code.
- **Rate limit:** 50 requests per 60 s per user. `X-Ratelimit-Limit` and `X-Ratelimit-Remaining` headers, plus `X-Ratelimit-Reset` as an ISO timestamp. A 429 includes `Retry-After` in seconds.
- **Pagination:** the cursor is `"<created ISO>:<id>"`. Page sizes above 5 silently fall back to 5.
- **Validation:** title required; stage must be one of `open`, `in_progress`, `review`, `closed`; dependencies must exist and can't include the ticket itself; custom fields must be defined before use.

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

- **Actions are data.** Each action declares its inputs (type, required, default, choices). The interactive prompts, the `--flags`, validation and `--help` are all generated from that, so they can't drift apart. Adding an endpoint takes one decorated function.
- **Safe updates.** Since PUT replaces the whole ticket, `update` does fetch, merge, PUT. It reports which fields changed and sends nothing if nothing changed.
- **Validate before the network.** Ticket refs, stages, numbers and custom-field syntax are checked locally, so typos get an instant, specific message.

## Rate limits & pagination

- `list` follows `nextCursor` until it has `--limit` tickets, and never fetches a page it doesn't need. One request returns at most 5 tickets, so `--limit 20` costs about 4 requests of the 50 per minute.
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

79 tests, with HTTP mocked using `responses`, so no network is needed. They cover:
- **Actions**, against scrubbed real responses: pagination and limits, update merge semantics, clearing fields, custom fields, validation.
- **The HTTP client:** retries, `Retry-After` and the ISO reset header, error-code mapping, the host allowlist.
- **Setup:** existing account, wrong password, registration, and the keyring with env overrides.
- **The interactive update flow.**
- **Security and logging behaviour.**

Built test-first: each feature's tests were written and seen failing before the code. The git history shows the steps.

## Evidence

Both recordings are real sessions against the live API (rich's terminal recording, saved as SVG):
- [docs/demo-commands.svg](docs/demo-commands.svg): `test`, `create` with a dependency and a custom field, `list` across pages, `update` (and an update with nothing to change), the stage filter, and error handling for another user's ticket and a missing dependency.
- [docs/demo-interactive.svg](docs/demo-interactive.svg): the interactive menu; `update` showing current values as defaults.
- The rate-limit run above, with its log excerpt.

## Assumptions & limitations

- **"Setup" covers both** logging in and creating an account, since the app supports both.
- **Only your own tickets** are listed and viewable, because the API scopes everything to the logged-in user.
- **No server-side filters were found** (stage, search), so the stage filter runs on the client after paging through results.
- **Possible lost update:** two people editing the same ticket at once could overwrite each other. The API has no ETags or versions, so the CLI can't detect this.
- **Dependency cycles** (A depends on B, B depends on A) are accepted by the API, and the CLI doesn't block them.
- **Deleting tickets** isn't supported: no delete endpoint exists in the app.
- **Cursor format:** the CLI passes the API's cursor through unchanged and doesn't rely on its internal format.
- **Retry policy:** the API's `retryable` flag is logged, but retries follow HTTP semantics (429/5xx on safe methods). The flag is `true` even for a malformed-JSON 400, which retrying wouldn't fix.

## AI disclosure

I used **Claude Code** (Anthropic's AI coding assistant) throughout this assignment:
- **Preparation (the day before):** with its help, I built a generic REST-integration CLI template (HTTP client, actions, terminal UI, logging), which this project starts from. The first commit says so.
- **Reverse engineering:** it downloaded and read the minified JS bundles, and ran the `curl` probes that mapped the API's behaviour.
- **Implementation:** we worked test-first. It wrote the tests and code for each step, and I reviewed and ran them.
- **Documentation:** it drafted this README.

I made the design decisions (keyring storage, fetch-merge-PUT updates, error mapping by code, generated subcommands), reviewed the code, and verified every feature against the live API.

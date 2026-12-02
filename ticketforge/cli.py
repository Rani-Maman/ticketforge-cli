"""Terminal UI.

Two modes from the same action definitions:
  * interactive (default): menu -> prompts per input -> spinner -> table
  * scripted: ``run <action> -p key=value ... [--json]`` for automation/pipes

Exit codes: 0 ok, 1 API/network error, 2 bad input/config, 130 interrupted.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.logging import RichHandler
from rich.markup import escape
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table

from . import __version__
from .actions import Action, Input, Integration
from .client import ApiClient
from .config import build_auth, connection_from_env, load_dotenv
from .errors import AuthError, ConfigError, IntegrationError, ValidationError
from .integrations import INTEGRATION
from .observability import DEFAULT_LOG_FILE, setup_logging

log = logging.getLogger(__name__)
LOG_PATH: Path | None = None

console = Console()
err_console = Console(stderr=True)
MAX_CELL = 60


# --------------------------------------------------------------------------- rendering
def _cell(value: Any) -> str:
    """API data is untrusted: escape it so "[/]" or "[link=...]" is shown literally, not parsed as markup."""
    text = "" if value is None else str(value)
    return escape(text if len(text) <= MAX_CELL else text[: MAX_CELL - 1] + "…")


def render(result: Any, columns: tuple[str, ...] = ()) -> None:
    if result is None:
        console.print("[green]Done.[/]")
    elif isinstance(result, list):
        if not result:
            console.print("[yellow]No results.[/]")
            return
        if not isinstance(result[0], dict):
            for item in result:
                console.print(f"• {escape(str(item))}")
            return
        cols = list(columns) or list(result[0].keys())
        table = Table(show_lines=False, header_style="bold cyan", caption=f"{len(result)} item(s)")
        for col in cols:
            table.add_column(col.replace("_", " ").title(), overflow="fold")
        for row in result:
            table.add_row(*(_cell(row.get(c)) for c in cols))
        console.print(table)
    elif isinstance(result, dict):
        table = Table(show_header=False, box=None, padding=(0, 2))
        table.add_column(style="bold cyan")
        table.add_column()
        for key, value in result.items():
            table.add_row(escape(key.replace("_", " ").title()), escape(str(value)))
        console.print(Panel(table, expand=False))
    else:
        console.print(escape(str(result)))


def show_error(exc: IntegrationError) -> None:
    err_console.print(f"[bold red]✗[/] {escape(str(exc))}")


def report_unexpected_error() -> None:
    """Call from an ``except`` block: full traceback to the log file, short message to the user."""
    log.exception("unexpected error", extra={"event": "unhandled_error"})
    where = f"Details were written to {LOG_PATH}." if LOG_PATH else "Run with -v for details."
    err_console.print(f"[bold red]✗[/] Unexpected error (this is a bug). {escape(where)}")


def save_json(result: Any, filename: str) -> None:
    path = Path(filename).expanduser()
    path.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    console.print(f"[green]Saved to {escape(str(path.resolve()))}[/]")


# --------------------------------------------------------------------------- interactive mode
def prompt_input(spec: Input) -> Any:
    label = f"[bold]{spec.display_name}[/]"
    if spec.choices:
        label += f" [dim]({' / '.join(spec.choices)})[/]"
    elif spec.placeholder:
        label += f" [dim]({spec.placeholder})[/]"
    if not spec.required and spec.default is None:
        label += " [dim][optional][/]"
    default = None if spec.default is None else str(spec.default)
    while True:
        raw = Prompt.ask(label, default=default, password=spec.type == "secret", show_default=default is not None)
        try:
            return spec.parse(raw)
        except ValidationError as exc:
            console.print(f"  [red]{escape(str(exc))}[/]")


def run_with_spinner(client: ApiClient, action: Action, values: dict[str, Any]) -> Any:
    with console.status(f"[cyan]{action.title}…[/]") as status:
        client.on_wait = lambda secs, why: status.update(f"[yellow]{why}, retrying in {secs:.0f}s…[/]")
        try:
            return action(client, values)
        finally:
            client.on_wait = None


def connect_interactively(integration: Integration, client: ApiClient) -> ApiClient | None:
    """Test the connection; on auth failure offer to type a token instead of crashing."""
    while True:
        try:
            with console.status("[cyan]Testing connection…[/]"):
                message = integration.test_connection(client)
            console.print(f"[green]✓[/] {escape(message)}\n")
            return client
        except AuthError as exc:
            show_error(exc)
            token = Prompt.ask("Paste an API token (leave empty to quit)", password=True, default="",
                               show_default=False)
            if not token:
                return None
            conn = replace(client.connection, auth=build_auth("bearer", token))
            client = ApiClient(conn)
        except IntegrationError as exc:
            show_error(exc)
            if not Confirm.ask("Retry?", default=True):
                return None


def print_menu(integration: Integration) -> list[Action]:
    actions = list(integration)
    table = Table(box=None, show_header=False, padding=(0, 2))
    table.add_column(style="bold cyan", justify="right")
    table.add_column(style="bold")
    table.add_column(style="dim")
    for i, action in enumerate(actions, 1):
        flag = " [red](writes)[/]" if action.destructive else ""
        table.add_row(str(i), action.title + flag, action.description)
    table.add_row("t", "Test connection", "")
    table.add_row("q", "Quit", "")
    console.print(table)
    return actions


def interactive(integration: Integration, client: ApiClient) -> int:
    console.print(Panel.fit(
        f"[bold]{integration.name}[/] integration CLI v{__version__}\n"
        f"[dim]API: {client.connection.api_address} · auth: {client.connection.auth_mode}[/]\n"
        f"[dim]Ctrl+C cancels the current step · q quits[/]",
        border_style="cyan",
    ))
    connected = connect_interactively(integration, client)
    if connected is None:
        return 1
    client = connected

    while True:
        actions = print_menu(integration)
        try:
            choice = Prompt.ask("\n[bold]Choose an action[/]").strip().lower()
        except (KeyboardInterrupt, EOFError):
            break
        if choice in ("q", "quit", "exit"):
            break
        if choice in ("t", "test"):
            client = connect_interactively(integration, client) or client
            continue
        if choice.isdigit():
            if not 0 < int(choice) <= len(actions):
                show_error(ValidationError(f"Pick a number from 1 to {len(actions)}, t or q."))
                continue
            action = actions[int(choice) - 1]
        else:
            try:
                action = integration.get(choice)  # also accepts action names, e.g. "list_issues"
            except ValidationError as exc:
                show_error(exc)
                continue

        console.rule(f"[bold]{action.title}")
        try:
            values = {spec.name: prompt_input(spec) for spec in action.inputs}
            if action.destructive and not Confirm.ask(
                    f"[yellow]This will change data in {integration.name}. Continue?[/]", default=False):
                console.print("[dim]Cancelled.[/]\n")
                continue
            result = run_with_spinner(client, action, values)
            render(result, action.columns)
            if result:
                filename = Prompt.ask("[dim]Enter to continue, or a filename to save as JSON[/]", default="",
                                      show_default=False)
                if filename:
                    save_json(result, filename)
        except (KeyboardInterrupt, EOFError):
            console.print("\n[dim]Cancelled.[/]")
        except IntegrationError as exc:
            show_error(exc)
        except OSError as exc:  # e.g. saving to an unwritable path
            err_console.print(f"[red]✗ {escape(str(exc))}[/]")
        except Exception:  # a bug: keep the session alive, put the traceback in the log, not on screen
            report_unexpected_error()
        console.print()

    console.print("[dim]Bye![/]")
    return 0


# --------------------------------------------------------------------------- scripted mode
def parse_params(pairs: list[str]) -> dict[str, str]:
    params = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep or not key:
            raise ValidationError(f"Parameters must look like key=value, got {pair!r}.")
        params[key.strip()] = value
    return params


def list_actions(integration: Integration) -> None:
    for action in integration:
        console.print(f"[bold cyan]{action.name}[/] - {action.description}")
        for spec in action.inputs:
            extra = "required" if spec.required else f"default={spec.default}" if spec.default is not None \
                else "optional"
            choices = f" one of {'|'.join(spec.choices)}" if spec.choices else ""
            console.print(f"    {spec.name} ({spec.type}, {extra}){choices}")


def run_once(integration: Integration, client: ApiClient, args: argparse.Namespace) -> int:
    action = integration.get(args.action)
    values = action.parse_inputs(parse_params(args.param))
    if action.destructive and not args.yes:
        raise ValidationError(f"{action.name} changes data; pass --yes to confirm.")
    result = action(client, values)
    if args.json:
        print(json.dumps(result, indent=2, default=str))
    else:
        render(result, action.columns)
    return 0


# --------------------------------------------------------------------------- entrypoint
def build_parser(integration: Integration) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ticketforge",
        description=f"Interactive CLI for the {integration.name} API. Runs interactively with no command.",
        epilog="Credentials are read from the environment / .env (API_TOKEN, AUTH_TYPE, ...).",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="log HTTP requests (secrets never logged)")
    parser.add_argument("--log-file", metavar="PATH",
                        help=f"JSON-lines log file (default: $LOG_FILE or {DEFAULT_LOG_FILE}; 'none' disables)")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("actions", help="list available actions and their inputs")
    sub.add_parser("test", help="test the connection")
    run = sub.add_parser("run", help="run one action non-interactively")
    run.add_argument("action")
    run.add_argument("-p", "--param", action="append", default=[], metavar="KEY=VALUE")
    run.add_argument("--json", action="store_true", help="print raw JSON (for piping to jq, files, ...)")
    run.add_argument("--yes", action="store_true", help="confirm actions that change data")
    return parser


def _force_utf8_output() -> None:
    """Windows consoles may use a legacy code page (e.g. cp1255) that can't print ✓ / … ."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and (stream.encoding or "").lower() not in ("utf-8", "utf8"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def main(argv: list[str] | None = None, integration: Integration = INTEGRATION) -> int:
    _force_utf8_output()
    args = build_parser(integration).parse_args(argv)
    load_dotenv()
    global LOG_PATH
    LOG_PATH = setup_logging(
        args.verbose,
        args.log_file or os.environ.get("LOG_FILE") or DEFAULT_LOG_FILE,
        console_handler=RichHandler(console=err_console, show_path=False, show_time=False),
    )
    log.info("session started", extra={"event": "session_started", "command": args.command or "interactive",
                                       "integration": integration.name, "version": __version__})

    try:
        client = ApiClient(connection_from_env(integration.default_api_address))
        if args.command == "actions":
            list_actions(integration)
            return 0
        if args.command == "test":
            console.print(f"[green]✓[/] {escape(integration.test_connection(client))}")
            return 0
        if args.command == "run":
            return run_once(integration, client, args)
        return interactive(integration, client)
    except (ValidationError, ConfigError) as exc:
        show_error(exc)
        return 2
    except IntegrationError as exc:
        show_error(exc)
        return 1
    except KeyboardInterrupt:
        err_console.print("\n[dim]Interrupted.[/]")
        return 130
    except Exception:
        report_unexpected_error()
        return 1

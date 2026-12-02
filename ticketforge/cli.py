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
from pathlib import Path
from typing import Any

from requests.auth import HTTPBasicAuth
from rich.console import Console
from rich.logging import RichHandler
from rich.markup import escape
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table

from . import __version__, settings
from .actions import Action, Input, Integration
from .client import ApiClient
from .connection import Connection
from .errors import ApiError, AuthError, ConfigError, ConfirmationRequired, IntegrationError, ValidationError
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


def render(result: Any, columns: tuple[str, ...] = (), renderer=None) -> None:
    if renderer is not None and result is not None:  # custom view: board, tree, stats
        console.print(renderer(result))
        return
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
        table.add_column(overflow="fold")  # wrap long descriptions instead of cutting them off
        for key, value in result.items():
            if value in (None, ""):  # e.g. 'owner' isn't returned by create: don't show blank rows
                continue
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
def prompt_input(spec: Input, current: str | None = None) -> Any:
    """Ask for one input. ``current`` (from an action's prefill) becomes the default: Enter keeps it."""
    label = f"[bold]{spec.display_name}[/]"
    if spec.choices:
        label += f" [dim]({' / '.join(spec.choices)})[/]"
    elif spec.placeholder:
        label += f" [dim]({spec.placeholder})[/]"
    if current is None and not spec.required and spec.default is None:
        label += " [dim][optional][/]"
    default = current if current is not None else (None if spec.default is None else str(spec.default))
    while True:
        raw = Prompt.ask(label, default=default, password=spec.type == "secret",
                         show_default=bool(default))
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


def ask_non_empty(label: str, *, password: bool = False, default: str | None = None) -> str:
    while True:
        value = Prompt.ask(label, password=password, default=default, show_default=bool(default)) or ""
        if value.strip():
            return value.strip() if not password else value
        console.print("  [red]This can't be empty.[/]")


def run_setup(integration: Integration) -> ApiClient | None:
    """Configure the connection: URL, account (existing or new), verify live, then save."""
    console.print(Panel.fit(
        f"[bold]{integration.name} setup[/]\n"
        "[dim]Your password is stored in the OS credential store, never in a file.[/]",
        border_style="cyan",
    ))
    console.print("[dim]Press Enter at a prompt to accept the value shown in (parentheses).[/]\n")
    while True:
        try:
            api_address = settings.normalize_url(
                Prompt.ask("[bold]TicketForge URL[/]", default=settings.DEFAULT_APP_URL))
            break
        except ConfigError as exc:
            show_error(exc)

    while True:
        has_account = Confirm.ask("Do you already have a TicketForge account?", default=True)
        username = ask_non_empty("[bold]Username[/]")
        password = ask_non_empty("[bold]Password[/]", password=True)
        try:
            if not has_account:
                if ask_non_empty("[bold]Repeat password[/]", password=True) != password:
                    console.print("  [red]Passwords don't match, let's try again.[/]")
                    continue
                with console.status("[cyan]Creating account…[/]"):
                    ApiClient(Connection(api_address)).post("/user/register",
                                                            json={"username": username, "password": password})
                console.print(f"[green]✓[/] Account {escape(username)} created")
            client = ApiClient(Connection(api_address, HTTPBasicAuth(username, password)))
            with console.status("[cyan]Checking credentials…[/]"):
                integration.test_connection(client)
        except AuthError:
            show_error(AuthError("Wrong username or password."))
            continue
        except ApiError as exc:  # e.g. username already taken
            show_error(exc)
            continue
        break

    path = settings.save(api_address, username, password)
    log.info("setup completed", extra={"event": "setup_completed", "api_address": api_address})
    console.print(f"[green]✓[/] Connected as [bold]{escape(username)}[/].")
    console.print(f"  [dim]Config (URL + username):[/] {escape(str(path))}")
    console.print("  [dim]Password:[/] OS credential store (Credential Manager on Windows), not in any file\n")
    return client


def connect_interactively(integration: Integration, client: ApiClient) -> ApiClient | None:
    """Test the connection; on auth failure offer to run setup instead of crashing."""
    while True:
        try:
            with console.status("[cyan]Testing connection…[/]"):
                message = integration.test_connection(client)
            console.print(f"[green]✓[/] {escape(message)}\n")
            return client
        except AuthError as exc:
            show_error(exc)
            if not Confirm.ask("Run setup now?", default=True):
                return None
            return run_setup(integration)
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
    table.add_row("s", "Setup / switch account", "")
    table.add_row("t", "Test connection", "")
    table.add_row("q", "Quit", "")
    console.print(table)
    return actions


def interactive(integration: Integration, client: ApiClient) -> int:
    user = getattr(client.connection.auth, "username", None) if client else None
    console.print(Panel.fit(
        f"[bold]{integration.name}[/] CLI v{__version__}\n"
        + (f"[dim]API: {escape(client.connection.api_address)} · user: {escape(str(user))}[/]\n" if client else "")
        + "[dim]Ctrl+C cancels the current step · q quits[/]",
        border_style="cyan",
    ))
    connected = connect_interactively(integration, client) if client else run_setup(integration)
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
        if choice in ("s", "setup"):
            try:
                client = run_setup(integration) or client
            except (KeyboardInterrupt, EOFError):
                console.print("\n[dim]Setup cancelled; keeping the current account.[/]\n")
            continue
        if choice.isdigit():
            if not 0 < int(choice) <= len(actions):
                show_error(ValidationError(f"Pick a number from 1 to {len(actions)}, s, t or q."))
                continue
            action = actions[int(choice) - 1]
        else:
            try:
                action = integration.get(choice)  # also accepts action names, e.g. "update"
            except ValidationError as exc:
                show_error(exc)
                continue

        console.rule(f"[bold]{action.title}")
        try:
            values: dict[str, Any] = {}
            current: dict[str, str] = {}
            for i, spec in enumerate(action.inputs):
                if not spec.prompt:  # flag-only inputs (e.g. allow_duplicate) are set via confirmation instead
                    values[spec.name] = spec.default
                    continue
                values[spec.name] = prompt_input(spec, current.get(spec.name))
                if i == 0 and action.prefill:  # e.g. update: load the ticket, offer its values as defaults
                    with console.status("[cyan]Loading current values…[/]"):
                        current = action.prefill(client, values)
                    console.print("[dim]Press Enter to keep the current value.[/]")
            if action.destructive and not Confirm.ask(
                    f"[yellow]This will change data in {integration.name}. Continue?[/]", default=False):
                console.print("[dim]Cancelled.[/]\n")
                continue
            while True:
                try:
                    result = run_with_spinner(client, action, values)
                    break
                except ConfirmationRequired as exc:  # e.g. duplicate title: ask, then run again if confirmed
                    if not Confirm.ask(f"[yellow]{escape(str(exc))}[/]", default=False):
                        raise KeyboardInterrupt from None
                    values.update(exc.override)
            render(result, action.columns, action.renderer)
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
    action = integration.get(args.command)
    raw = {}
    for spec in action.inputs:
        value = getattr(args, spec.name, None)
        if isinstance(value, list):  # several positional refs: close TF-1 TF-2
            value = ", ".join(value)
        if value is not None:
            raw[spec.name] = str(value)
    values = action.parse_inputs(raw)
    if action.destructive and not args.yes:
        raise ValidationError(f"{action.name} changes data; pass --yes to confirm.")
    try:
        result = action(client, values)
    except ConfirmationRequired as exc:  # no one to ask in scripted mode: explain which flag says "yes"
        flags = " ".join("--" + name.replace("_", "-") for name in exc.override)
        raise ValidationError(f"{exc} Pass {flags} to do it anyway.") from None
    if args.json:
        print(json.dumps(result, indent=2, default=str))
    else:
        render(result, action.columns, action.renderer)
    return 0


# --------------------------------------------------------------------------- entrypoint
BUILTIN_COMMANDS = ("setup", "logout", "test", "actions", "help")


def build_parser(integration: Integration) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ticketforge",
        description=f"Manage {integration.name} tickets from the terminal. "
                    "Run without a command for the interactive menu.",
        epilog="Credentials: run 'setup' once (password goes to the OS keyring), or set "
               "TICKETFORGE_URL / TICKETFORGE_USERNAME / TICKETFORGE_PASSWORD.",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="show HTTP requests and debug logs")
    parser.add_argument("--log-file", metavar="PATH",
                        help=f"JSON-lines log file (default: $LOG_FILE or {DEFAULT_LOG_FILE}; 'none' disables)")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    sub.add_parser("setup", help="connect to TicketForge (or create an account)")
    sub.add_parser("logout", help="forget saved URL, username and password")
    sub.add_parser("test", help="check the saved connection")
    sub.add_parser("actions", help="list commands and their inputs")
    help_cmd = sub.add_parser("help", help="show help, or 'help COMMAND' for one command")
    help_cmd.add_argument("topic", nargs="?", metavar="COMMAND", help="command to describe")

    # one subcommand per action, generated from its declared inputs
    for action in integration:
        cmd = sub.add_parser(action.name, help=action.title, description=action.description)
        for spec in action.inputs:
            hint = " | ".join(spec.choices) if spec.choices else spec.placeholder
            help_text = spec.display_name + (f" ({hint})" if hint else "")
            if spec.default is not None and spec.type != "boolean":
                help_text += f" [default: {spec.default}]"
            if spec.name == "ref":
                cmd.add_argument("ref", help=help_text)
            elif spec.name == "refs":
                cmd.add_argument("refs", nargs="+", metavar="REF", help="one or more tickets, e.g. TF-1 TF-2")
            elif spec.type == "boolean":
                cmd.add_argument("--" + spec.name.replace("_", "-"), dest=spec.name, action="store_true",
                                 help=help_text)
            else:
                cmd.add_argument("--" + spec.name.replace("_", "-"), dest=spec.name, metavar="VALUE",
                                 help=help_text + (" [required]" if spec.required else ""))
        cmd.add_argument("--json", action="store_true", help="print raw JSON (for piping to jq, files, ...)")
        if action.destructive:
            cmd.add_argument("--yes", action="store_true", help="confirm this change")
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
    parser = build_parser(integration)
    args = parser.parse_args(argv)
    global LOG_PATH
    LOG_PATH = setup_logging(
        args.verbose,
        args.log_file or os.environ.get("LOG_FILE") or DEFAULT_LOG_FILE,
        console_handler=RichHandler(console=err_console, show_path=False, show_time=False),
    )
    log.info("session started", extra={"event": "session_started", "command": args.command or "interactive",
                                       "integration": integration.name, "version": __version__})

    try:
        if args.command == "help":
            if args.topic:
                try:
                    parser.parse_args([args.topic, "--help"])
                except SystemExit:
                    pass
            else:
                parser.print_help()
            return 0
        if args.command == "setup":
            return 0 if run_setup(integration) else 1
        if args.command == "logout":
            settings.clear()
            console.print("[green]✓[/] Saved TicketForge credentials removed.")
            return 0
        if args.command == "actions":
            list_actions(integration)
            return 0
        try:
            client: ApiClient | None = ApiClient(settings.load_connection())
        except ConfigError:
            if args.command is not None:
                raise
            client = None  # interactive mode walks the user through setup instead
        if args.command == "test":
            console.print(f"[green]✓[/] {escape(integration.test_connection(client))}")
            return 0
        if args.command is not None:
            return run_once(integration, client, args)
        return interactive(integration, client)
    except (ValidationError, ConfigError) as exc:
        show_error(exc)
        return 2
    except IntegrationError as exc:
        show_error(exc)
        return 1
    except (KeyboardInterrupt, EOFError):
        err_console.print("\n[dim]Interrupted.[/]")
        return 130
    except Exception:
        report_unexpected_error()
        return 1

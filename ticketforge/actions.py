"""Declarative actions with typed inputs.

Mirrors Blink's model of an action: a name, a description, and a list of inputs
(name, display_name, type, required, default, placeholder). Declaring inputs as
data means the CLI can prompt for them, validate them, and list them in help
for free, and adding a new action is a single decorated function.
"""

from __future__ import annotations

import difflib
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator

from .client import ApiClient
from .errors import ConfirmationRequired, UnexpectedResponseError, ValidationError

log = logging.getLogger(__name__)

TRUE_WORDS = {"y", "yes", "true", "1", "on"}
FALSE_WORDS = {"n", "no", "false", "0", "off"}


@dataclass(frozen=True)
class Input:
    name: str
    display_name: str
    type: str = "text"  # text | number | boolean | choice | secret
    required: bool = False
    default: Any = None
    placeholder: str = ""
    choices: tuple[str, ...] = ()
    min_value: int | None = None
    max_value: int | None = None
    prompt: bool = True  # False: only settable via a CLI flag / confirmation, never asked interactively

    def parse(self, raw: str | None) -> Any:
        if raw is None or not str(raw).strip():
            if self.default is not None:
                return self.default
            if self.required:
                raise ValidationError(f"{self.display_name} is required.")
            return None
        raw = str(raw).strip()

        if self.type == "number":
            try:
                value = int(raw)
            except ValueError:
                raise ValidationError(f"{self.display_name} must be a whole number, got {raw!r}.") from None
            if self.min_value is not None and value < self.min_value:
                raise ValidationError(f"{self.display_name} must be at least {self.min_value}.")
            if self.max_value is not None and value > self.max_value:
                raise ValidationError(f"{self.display_name} must be at most {self.max_value}.")
            return value

        if self.type == "boolean":
            if raw.lower() in TRUE_WORDS:
                return True
            if raw.lower() in FALSE_WORDS:
                return False
            raise ValidationError(f"{self.display_name} must be yes or no.")

        if self.type == "choice":
            for choice in self.choices:
                if raw.lower() == choice.lower():
                    return choice
            raise ValidationError(f"{self.display_name} must be one of: {', '.join(self.choices)}.")

        return raw


@dataclass(frozen=True)
class Action:
    name: str
    title: str
    description: str
    run: Callable[..., Any]
    inputs: tuple[Input, ...] = ()
    columns: tuple[str, ...] = ()  # preferred columns for table output
    destructive: bool = False  # creates/changes/deletes something -> confirm first
    # interactive mode: called after the first input is entered; returns current values used as prompt defaults
    prefill: Callable[[ApiClient, dict[str, Any]], dict[str, str]] | None = None
    # optional custom view (board, tree, ...); gets the action's result, returns a rich renderable
    renderer: Callable[[Any], Any] | None = None

    def parse_inputs(self, raw: dict[str, str | None]) -> dict[str, Any]:
        known = {i.name for i in self.inputs}
        unknown = set(raw) - known
        if unknown:
            raise ValidationError(
                f"Unknown parameter(s) for {self.name}: {', '.join(sorted(unknown))}. "
                f"Expected: {', '.join(sorted(known)) or 'none'}."
            )
        values, errors = {}, []
        for spec in self.inputs:
            try:
                values[spec.name] = spec.parse(raw.get(spec.name))
            except ValidationError as exc:
                errors.append(str(exc))
        if errors:
            raise ValidationError(" ".join(errors))
        return values

    def __call__(self, client: ApiClient, values: dict[str, Any]) -> Any:
        """Run the action, log its outcome, and turn response-shape surprises into a clean error.

        Input *names* are logged, never their values (they may be user data).
        """
        started = time.perf_counter()
        outcome, error_type, count = "ok", None, None
        try:
            result = self.run(client, **values)
            count = len(result) if isinstance(result, (list, dict)) else None
            return result
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            outcome, error_type = "error", UnexpectedResponseError.__name__
            log.info("response shape mismatch in %s", self.name, exc_info=True,
                     extra={"event": "response_shape_mismatch", "action": self.name})
            raise UnexpectedResponseError(
                f"The API returned an unexpected response for '{self.title}' "
                f"(missing or changed field: {exc}). The API may have changed; see the log for details."
            ) from exc
        except ConfirmationRequired:
            outcome = "needs_confirmation"
            raise
        except Exception as exc:
            outcome, error_type = "error", type(exc).__name__
            raise
        finally:
            duration = int((time.perf_counter() - started) * 1000)
            log.info("action %s finished: %s (%d ms)", self.name, outcome, duration, extra={
                "event": "action_completed", "action": self.name, "outcome": outcome, "error_type": error_type,
                "duration_ms": duration, "result_count": count, "inputs": sorted(values)})


@dataclass
class Integration:
    """A named collection of actions plus how to test the connection."""

    name: str
    default_api_address: str
    test_connection: Callable[[ApiClient], str]
    docs_url: str = ""
    actions: dict[str, Action] = field(default_factory=dict)

    def action(self, name: str, title: str, description: str, *, inputs: tuple[Input, ...] = (),
               columns: tuple[str, ...] = (), destructive: bool = False,
               prefill: Callable[[ApiClient, dict[str, Any]], dict[str, str]] | None = None,
               renderer: Callable[[Any], Any] | None = None):
        def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            if name in self.actions:
                raise ValueError(f"duplicate action {name!r}")
            self.actions[name] = Action(name, title, description, fn, tuple(inputs), tuple(columns), destructive,
                                        prefill, renderer)
            return fn

        return decorator

    def __iter__(self) -> Iterator[Action]:
        return iter(self.actions.values())

    def get(self, name: str) -> Action:
        try:
            return self.actions[name]
        except KeyError:
            close = difflib.get_close_matches(name, self.actions, n=1)
            hint = f" Did you mean {close[0]!r}?" if close else ""
            raise ValidationError(f"Unknown action {name!r}.{hint}") from None

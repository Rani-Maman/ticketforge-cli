"""Logging for monitoring.

* A rotating **JSON-lines log file** (one event per line) that's easy to grep, `jq`, or ship to a log
  pipeline / SIEM. Each record carries a ``run_id`` so one CLI session's events can be grouped.
* Events use ``extra={"event": "<name>", ...fields}``. Events emitted:
  http_request, http_network_error, retry, ratelimit_low, api_deprecation, action_completed,
  unhandled_error.
* Only metadata is logged: method, redacted URL, status, timing, request ids, rate-limit headers.
  Never secrets, request/response bodies, or user-entered input values.
* The terminal shows warnings by default and everything with ``-v``.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

ROOT_LOGGER = "ticketforge"
DEFAULT_LOG_FILE = "logs/ticketforge.log"
RUN_ID = uuid.uuid4().hex[:8]

_STANDARD_ATTRS = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime"}
_OWN_HANDLER = "_ticketforge_handler"


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "run_id": RUN_ID,
            "msg": record.getMessage(),
        }
        data.update({k: v for k, v in record.__dict__.items() if k not in _STANDARD_ATTRS and not k.startswith("_")})
        if record.exc_info:
            data["exc"] = self.formatException(record.exc_info)
        return json.dumps(data, default=str, ensure_ascii=False)


def setup_logging(verbose: bool, log_file: str | None = DEFAULT_LOG_FILE, console_handler: logging.Handler | None = None
                  ) -> Path | None:
    """(Re)configure the package logger. Returns the log file path, or None if file logging is off."""
    logger = logging.getLogger(ROOT_LOGGER)
    logger.setLevel(logging.DEBUG)
    for handler in [h for h in logger.handlers if getattr(h, _OWN_HANDLER, False)]:
        logger.removeHandler(handler)
        handler.close()

    def add(handler: logging.Handler, level: int) -> None:
        handler.setLevel(level)
        setattr(handler, _OWN_HANDLER, True)
        logger.addHandler(handler)

    if console_handler is not None:
        if not verbose:  # tracebacks belong in the file; the user already gets a short message
            console_handler.addFilter(lambda record: not record.exc_info)
        add(console_handler, logging.DEBUG if verbose else logging.WARNING)

    if not log_file or log_file.lower() == "none":
        return None
    path = Path(log_file).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    file_handler = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    file_handler.setFormatter(JsonFormatter())
    add(file_handler, logging.DEBUG if verbose else logging.INFO)
    return path

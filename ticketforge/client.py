"""A small, robust REST client.

What it handles so actions don't have to:
  * base URL + auth from the Connection, host allowlist
  * timeouts on every request
  * retries with exponential backoff + jitter for network errors and 5xx
    (only for idempotent methods), and for 429 honouring Retry-After /
    X-RateLimit-Reset
  * mapping HTTP failures to typed, user-readable errors
  * pagination (Link header by default; cursor / page-number strategies included)
"""

from __future__ import annotations

import email.utils
import logging
import random
import time
from datetime import datetime
from typing import Any, Callable, Iterator, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests

from .connection import Connection
from .errors import (
    ApiError,
    AuthError,
    ConfigError,
    ForbiddenError,
    NetworkError,
    NotFoundError,
    RateLimitError,
    UnexpectedResponseError,
)

log = logging.getLogger(__name__)

IDEMPOTENT_METHODS = {"GET", "HEAD", "OPTIONS", "PUT", "DELETE"}
RETRYABLE_STATUS = {429, 500, 502, 503, 504}
# error codes in the response body -> error type (checked in addition to the HTTP status)
ERROR_CODES = {
    "unauthorized": AuthError,
    "forbidden": ForbiddenError,
    "not_found": NotFoundError,
    "rate_limit_exceeded": RateLimitError,
}
# provider request ids: quote these when reporting an issue to the vendor's support
REQUEST_ID_HEADERS = ("X-Request-Id", "X-GitHub-Request-Id", "Request-Id", "X-Amzn-RequestId", "CF-Ray")

SENSITIVE_PARAMS = {"key", "api_key", "apikey", "api-key", "token", "access_token", "auth", "password",
                    "secret", "client_secret", "signature", "sig"}


def redact_url(url: str) -> str:
    """Mask secret-looking query params so URLs are safe to log or show."""
    parts = urlsplit(url)
    if not parts.query:
        return url
    query = [(k, "***" if k.lower() in SENSITIVE_PARAMS else v) for k, v in parse_qsl(parts.query, keep_blank_values=True)]
    return urlunsplit(parts._replace(query=urlencode(query, safe="*")))


def redact_params(params: dict | None) -> dict | None:
    if not params:
        return params
    return {k: "***" if str(k).lower() in SENSITIVE_PARAMS else v for k, v in params.items()}


# next_page(response, parsed_body, current_params) -> (url or None for "same url", params) | None to stop
NextPage = Callable[[requests.Response, Any, dict], Optional[tuple[Optional[str], Optional[dict]]]]


# --------------------------------------------------------------------------- pagination strategies
def link_header_next(resp: requests.Response, body: Any, params: dict):
    """RFC 5988 ``Link: <...>; rel="next"`` (GitHub, GitLab, Okta, ...)."""
    url = resp.links.get("next", {}).get("url")
    return (url, None) if url else None


def cursor_next(cursor_field: str, cursor_param: str) -> NextPage:
    """Cursor in the body, e.g. ``{"meta": {"next_cursor": "abc"}}`` -> ``?cursor=abc``."""

    def _next(resp, body, params):
        value: Any = body
        for key in cursor_field.split("."):
            value = value.get(key) if isinstance(value, dict) else None
        return (None, {**params, cursor_param: value}) if value else None

    return _next


def page_number_next(page_param: str = "page", start: int = 1) -> NextPage:
    """``?page=1, 2, 3 ...`` until an empty page comes back."""

    def _next(resp, body, params):
        return None, {**params, page_param: int(params.get(page_param, start)) + 1}

    return _next


# --------------------------------------------------------------------------- client
class ApiClient:
    def __init__(
        self,
        connection: Connection,
        *,
        timeout: float | tuple[float, float] = (5, 30),
        max_retries: int = 3,
        backoff_base: float = 1.0,
        max_wait: float = 60.0,
        user_agent: str = "ticketforge-cli/0.1",
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
        on_wait: Callable[[float, str], None] | None = None,
    ):
        self.connection = connection
        self.timeout = timeout
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.max_wait = max_wait
        self._sleep = sleep
        self.on_wait = on_wait  # lets the UI say "rate limited, retrying in 3s..."
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": user_agent, "Accept": "application/json"})
        self.session.auth = connection.auth
        self._warned_ratelimit = False
        self._warned_deprecations: set[str] = set()

    # ---- public helpers
    def get(self, path: str, **kw) -> Any:
        return self.request("GET", path, **kw)

    def post(self, path: str, **kw) -> Any:
        return self.request("POST", path, **kw)

    def patch(self, path: str, **kw) -> Any:
        return self.request("PATCH", path, **kw)

    def put(self, path: str, **kw) -> Any:
        return self.request("PUT", path, **kw)

    def delete(self, path: str, **kw) -> Any:
        return self.request("DELETE", path, **kw)

    def request(self, method: str, path: str, **kw) -> Any:
        return self.parse(self.send(method, path, **kw))

    def paginate(
        self,
        path: str,
        *,
        params: dict | None = None,
        items: Callable[[Any], list] | None = None,
        next_page: NextPage = link_header_next,
        limit: int | None = None,
        max_pages: int = 100,
    ) -> Iterator[Any]:
        """Yield items across pages, stopping at ``limit`` items or ``max_pages`` pages."""
        url: str = path
        page_params: dict | None = dict(params or {})
        seen: set[str] = set()
        yielded = 0
        for _ in range(max_pages):
            key = f"{url}|{sorted((page_params or {}).items())}"
            if key in seen:  # defensive: a buggy API returning the same "next" forever
                log.warning("pagination loop detected at %s; stopping", redact_url(url))
                return
            seen.add(key)

            resp = self.send("GET", url, params=page_params)
            body = self.parse(resp)
            page = items(body) if items else body
            if not page:
                return
            for item in page:
                yield item
                yielded += 1
                if limit is not None and yielded >= limit:
                    return
            nxt = next_page(resp, body, page_params or {})
            if not nxt:
                return
            url, page_params = (nxt[0] or url), nxt[1]
        log.warning("stopped after max_pages=%d", max_pages)

    # ---- core
    def send(self, method: str, path: str, *, params: dict | None = None, json: Any = None,
             headers: dict | None = None) -> requests.Response:
        method = method.upper()
        url = self.connection.url_for(path)
        if not self.connection.allows(url):
            raise ConfigError(
                f"Refusing to send credentials to {redact_url(url)}: "
                f"it is outside the API address {self.connection.api_address}"
            )
        safe_url = redact_url(url)

        for attempt in range(self.max_retries + 1):
            last_attempt = attempt == self.max_retries
            started = time.perf_counter()
            try:
                log.debug("-> %s %s params=%s", method, safe_url, redact_params(params))
                resp = self.session.request(method, url, params=params, json=json, headers=headers,
                                            timeout=self.timeout)
            except (requests.ConnectionError, requests.Timeout) as exc:
                log.warning("%s %s failed: %s", method, safe_url, type(exc).__name__, extra={
                    "event": "http_network_error", "method": method, "url": safe_url, "attempt": attempt + 1,
                    "error_type": type(exc).__name__, "duration_ms": self._ms_since(started)})
                if not last_attempt and method in IDEMPOTENT_METHODS:
                    self._wait(self._backoff(attempt), f"network error ({type(exc).__name__})")
                    continue
                raise NetworkError(
                    f"Could not reach {self.connection.api_address} ({type(exc).__name__}). "
                    "Check your network / API address."
                ) from exc

            self._observe(resp, method, safe_url, attempt, started)
            rate_limited = self._is_rate_limited(resp)
            if not last_attempt and (rate_limited or (resp.status_code in RETRYABLE_STATUS
                                                       and method in IDEMPOTENT_METHODS)):
                delay = self._retry_after(resp)
                delay = self._backoff(attempt) if delay is None else delay
                if delay > self.max_wait:
                    raise RateLimitError(
                        f"Rate limited by the API; it asks to wait {int(delay)}s. Try again later.",
                        retry_after=delay, status=resp.status_code,
                    )
                self._wait(delay, "rate limited" if rate_limited else f"HTTP {resp.status_code}")
                continue

            self._raise_for_status(resp)
            return resp
        raise AssertionError("unreachable")  # pragma: no cover

    @staticmethod
    def parse(resp: requests.Response) -> Any:
        if resp.status_code == 204 or not resp.content:
            return None
        if "json" in resp.headers.get("Content-Type", ""):
            try:
                return resp.json()
            except ValueError:
                raise UnexpectedResponseError(
                    f"The API returned invalid JSON (HTTP {resp.status_code}).", resp.status_code) from None
        return resp.text

    # ---- monitoring
    @staticmethod
    def _ms_since(started: float) -> int:
        return int((time.perf_counter() - started) * 1000)

    def _observe(self, resp: requests.Response, method: str, safe_url: str, attempt: int, started: float) -> None:
        """One structured outcome event per HTTP response, plus warnings worth acting on."""
        h = resp.headers
        remaining, limit = h.get("X-RateLimit-Remaining"), h.get("X-RateLimit-Limit")
        duration = self._ms_since(started)
        log.info("%s %s -> %s (%d ms)", method, safe_url, resp.status_code, duration, extra={
            "event": "http_request", "method": method, "url": safe_url, "status": resp.status_code,
            "duration_ms": duration, "attempt": attempt + 1,
            "request_id": next((h[k] for k in REQUEST_ID_HEADERS if k in h), None),
            "ratelimit_remaining": remaining, "ratelimit_limit": limit,
        })

        # rate-limit budget running low (warn once per client so the UI isn't spammed)
        try:
            low = remaining is not None and limit and int(remaining) <= max(1, int(limit) // 10)
        except ValueError:
            low = False
        if low and not self._warned_ratelimit:
            self._warned_ratelimit = True
            log.warning("API rate limit nearly used up: %s of %s requests left", remaining, limit, extra={
                "event": "ratelimit_low", "ratelimit_remaining": remaining, "ratelimit_limit": limit,
                "ratelimit_reset": h.get("X-RateLimit-Reset")})

        # provider says this endpoint is going away (RFC 8594 Sunset / Deprecation header)
        if ("Deprecation" in h or "Sunset" in h) and safe_url.split("?")[0] not in self._warned_deprecations:
            self._warned_deprecations.add(safe_url.split("?")[0])
            log.warning("API endpoint is deprecated: %s (sunset: %s)", safe_url, h.get("Sunset", "unknown"), extra={
                "event": "api_deprecation", "url": safe_url, "deprecation": h.get("Deprecation"),
                "sunset": h.get("Sunset"), "link": h.get("Link")})

    # ---- internals
    def _wait(self, seconds: float, reason: str) -> None:
        log.info("%s; retrying in %.1fs", reason, seconds,
                 extra={"event": "retry", "reason": reason, "delay_s": round(seconds, 2)})
        if self.on_wait:
            self.on_wait(seconds, reason)
        self._sleep(seconds)

    def _backoff(self, attempt: int) -> float:
        return min(self.backoff_base * (2 ** attempt) + random.uniform(0, self.backoff_base / 2), self.max_wait)

    @staticmethod
    def _is_rate_limited(resp: requests.Response) -> bool:
        if resp.status_code == 429:
            return True
        # GitHub-style: 403 with remaining == 0
        return resp.status_code == 403 and resp.headers.get("X-RateLimit-Remaining") == "0"

    @staticmethod
    def _retry_after(resp: requests.Response) -> float | None:
        value = resp.headers.get("Retry-After")
        if value:
            if value.strip().isdigit():
                return float(value)
            try:
                when = email.utils.parsedate_to_datetime(value)
                return max(0.0, when.timestamp() - time.time())
            except (TypeError, ValueError):
                pass
        reset = resp.headers.get("X-RateLimit-Reset")
        if reset and resp.headers.get("X-RateLimit-Remaining") == "0":
            try:
                return max(0.0, float(reset) - time.time())  # epoch seconds (GitHub style)
            except ValueError:
                pass
            try:  # ISO-8601 timestamp (TicketForge style: 2026-12-02T07:04:13.228Z)
                return max(0.0, datetime.fromisoformat(reset.replace("Z", "+00:00")).timestamp() - time.time())
            except ValueError:
                pass
        return None

    @staticmethod
    def _error_code(resp: requests.Response) -> str | None:
        try:
            body = resp.json()
        except ValueError:
            return None
        if isinstance(body, dict):
            for key in ("err", "code", "error"):
                if isinstance(body.get(key), str):
                    return body[key]
        return None

    @staticmethod
    def _error_message(resp: requests.Response) -> str:
        try:
            body = resp.json()
        except ValueError:
            return (resp.text or resp.reason or "").strip()[:300]
        if isinstance(body, dict):
            for key in ("message", "error_description", "detail", "error", "errors", "title"):
                value = body.get(key)
                if isinstance(value, dict):
                    value = value.get("message") or value
                if value:
                    return str(value)[:300]
        return str(body)[:300]

    def _raise_for_status(self, resp: requests.Response) -> None:
        if resp.ok:
            return
        status, msg = resp.status_code, self._error_message(resp)
        # Some APIs (TicketForge) return 400 for everything and put the meaning in an error code.
        code = self._error_code(resp)
        kind = ERROR_CODES.get(code or "")

        def make(cls, text):
            err = cls(text, status, msg) if cls is not RateLimitError else \
                RateLimitError(text, retry_after=self._retry_after(resp), status=status)
            err.code = code
            return err

        if status == 401 or kind is AuthError:
            raise make(AuthError, f"Authentication failed. Check your credentials (run setup again). {msg}")
        if self._is_rate_limited(resp) or kind is RateLimitError:
            raise make(RateLimitError, f"Rate limit exceeded. {msg}")
        if status == 403 or kind is ForbiddenError:
            raise make(ForbiddenError, f"Permission denied. {msg}")
        if status == 404 or kind is NotFoundError:
            raise make(NotFoundError, f"Not found. {msg}")
        if 400 <= status < 500:
            raise make(ApiError, f"Request rejected: {msg}")
        raise make(ApiError, f"The API had a server error ({status}). Try again later. {msg}")

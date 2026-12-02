"""Connection = where to talk to (API address) + how to authenticate.

Modelled on how Blink defines connections: every connection has an
"API Address", and requests to any other host/path are refused so credentials
can never leak to a different server (e.g. via a malicious pagination link).
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

from requests import PreparedRequest
from requests.auth import AuthBase, HTTPBasicAuth

from .errors import ConfigError

__all__ = ["BearerAuth", "HeaderAuth", "QueryParamAuth", "HTTPBasicAuth", "Connection"]


class BearerAuth(AuthBase):
    """``Authorization: Bearer <token>``"""

    def __init__(self, token: str):
        self.token = token

    def __call__(self, r: PreparedRequest) -> PreparedRequest:
        r.headers["Authorization"] = f"Bearer {self.token}"
        return r

    def __repr__(self) -> str:  # never print secrets
        return "BearerAuth(token=***)"


class HeaderAuth(AuthBase):
    """API key(s) in custom headers, e.g. ``x-apikey: <key>`` (VirusTotal) or ``Key: <key>`` (AbuseIPDB)."""

    def __init__(self, headers: dict[str, str]):
        self.headers = dict(headers)

    def __call__(self, r: PreparedRequest) -> PreparedRequest:
        r.headers.update(self.headers)
        return r

    def __repr__(self) -> str:
        return f"HeaderAuth(headers={sorted(self.headers)})"


class QueryParamAuth(AuthBase):
    """API key as a query parameter, e.g. ``?key=<key>`` (Shodan). Logged URLs are redacted by the client."""

    def __init__(self, param: str, value: str):
        self.param = param
        self.value = value

    def __call__(self, r: PreparedRequest) -> PreparedRequest:
        r.prepare_url(r.url, {self.param: self.value})
        return r

    def __repr__(self) -> str:
        return f"QueryParamAuth(param={self.param!r}, value=***)"


@dataclass(frozen=True)
class Connection:
    api_address: str
    auth: AuthBase | None = None
    name: str = "default"

    def __post_init__(self) -> None:
        parts = urlsplit(self.api_address)
        if parts.scheme not in ("https", "http") or not parts.netloc:
            raise ConfigError(
                f"Invalid API address {self.api_address!r}: expected something like https://api.example.com"
            )
        object.__setattr__(self, "api_address", self.api_address.rstrip("/"))

    @property
    def auth_mode(self) -> str:
        if self.auth is None:
            return "anonymous"
        return {BearerAuth: "bearer token", HeaderAuth: "API key header", QueryParamAuth: "API key param",
                HTTPBasicAuth: "basic auth"}.get(
            type(self.auth), type(self.auth).__name__
        )

    def url_for(self, path_or_url: str) -> str:
        if path_or_url.startswith(("http://", "https://")):
            return path_or_url
        return f"{self.api_address}/{path_or_url.lstrip('/')}"

    def allows(self, url: str) -> bool:
        """True if ``url`` is on the same scheme+host and under the API address path."""
        base, target = urlsplit(self.api_address), urlsplit(url)
        if (target.scheme, target.netloc.lower()) != (base.scheme, base.netloc.lower()):
            return False
        base_path = base.path.rstrip("/")
        return not base_path or target.path == base_path or target.path.startswith(base_path + "/")

"""Build a Connection from environment variables (optionally loaded from a .env file).

Supported variables (all optional except what your auth type needs):

    API_ADDRESS      base URL, defaults to the integration's default
    AUTH_TYPE        bearer | header | query | basic | none   (default: bearer if API_TOKEN set, else none)
    API_TOKEN        token / API key
    API_KEY_HEADER   header name for AUTH_TYPE=header (e.g. x-apikey)
    API_KEY_PARAM    query parameter name for AUTH_TYPE=query (e.g. key)
    API_USERNAME / API_PASSWORD   for AUTH_TYPE=basic

Secrets come from the environment, never from command-line flags (they would
end up in shell history and process listings).
"""

from __future__ import annotations

import os
from pathlib import Path

from requests.auth import HTTPBasicAuth

from .connection import BearerAuth, Connection, HeaderAuth, QueryParamAuth
from .errors import ConfigError


def load_dotenv(path: str | os.PathLike = ".env") -> None:
    """Minimal .env loader (KEY=VALUE lines). Existing env vars win."""
    p = Path(path)
    if not p.is_file():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def build_auth(auth_type: str, token: str | None = None, *, key_header: str | None = None,
               key_param: str | None = None, username: str | None = None, password: str | None = None):
    auth_type = auth_type.lower()
    if auth_type == "none":
        return None
    if auth_type == "bearer":
        if not token:
            raise ConfigError("AUTH_TYPE=bearer needs API_TOKEN")
        return BearerAuth(token)
    if auth_type == "header":
        if not (token and key_header):
            raise ConfigError("AUTH_TYPE=header needs API_TOKEN and API_KEY_HEADER")
        return HeaderAuth({key_header: token})
    if auth_type == "query":
        if not (token and key_param):
            raise ConfigError("AUTH_TYPE=query needs API_TOKEN and API_KEY_PARAM")
        return QueryParamAuth(key_param, token)
    if auth_type == "basic":
        if not (username and password):
            raise ConfigError("AUTH_TYPE=basic needs API_USERNAME and API_PASSWORD")
        return HTTPBasicAuth(username, password)
    raise ConfigError(f"Unknown AUTH_TYPE {auth_type!r} (expected bearer, header, basic or none)")


def connection_from_env(default_api_address: str, env: dict[str, str] | None = None) -> Connection:
    env = os.environ if env is None else env
    token = env.get("API_TOKEN") or None
    auth_type = env.get("AUTH_TYPE") or ("bearer" if token else "none")
    auth = build_auth(
        auth_type,
        token,
        key_header=env.get("API_KEY_HEADER"),
        key_param=env.get("API_KEY_PARAM"),
        username=env.get("API_USERNAME"),
        password=env.get("API_PASSWORD"),
    )
    return Connection(api_address=env.get("API_ADDRESS") or default_api_address, auth=auth)

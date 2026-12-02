"""Where the CLI keeps its connection settings.

* ``config.json`` (in ``~/.ticketforge`` or ``$TICKETFORGE_CONFIG_DIR``) holds the API address and
  username only.
* The password goes to the OS credential store via ``keyring`` (Windows Credential Manager,
  macOS Keychain, Secret Service on Linux). It is never written to a plain file.
* Environment variables override everything, for CI / containers / machines without a keyring:
  ``TICKETFORGE_URL``, ``TICKETFORGE_USERNAME``, ``TICKETFORGE_PASSWORD``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from requests.auth import HTTPBasicAuth

from .connection import Connection
from .errors import ConfigError

DEFAULT_APP_URL = "https://integrations-assignment-ticketforge.vercel.app"
API_PREFIX = "/api/tforge"
DEFAULT_API_ADDRESS = DEFAULT_APP_URL + API_PREFIX
KEYRING_SERVICE = "ticketforge-cli"
LOCAL_HOSTS = {"localhost", "127.0.0.1"}


def _keyring():
    import keyring  # imported lazily so tests / env-only setups don't need a backend

    return keyring


def config_dir() -> Path:
    return Path(os.environ.get("TICKETFORGE_CONFIG_DIR") or Path.home() / ".ticketforge")


def config_path() -> Path:
    return config_dir() / "config.json"


def normalize_url(raw: str) -> str:
    """Accept the web-app URL (what users see in the browser) and return the API base address."""
    url = raw.strip().rstrip("/")
    if "://" not in url:
        url = "https://" + url
    parts = urlsplit(url)
    if not parts.netloc:
        raise ConfigError(f"{raw!r} doesn't look like a URL.")
    if parts.scheme != "https" and parts.hostname not in LOCAL_HOSTS:
        raise ConfigError("Use an HTTPS URL: credentials are sent with every request.")
    if not parts.path.endswith(API_PREFIX):
        url += API_PREFIX
    return url


def _keyring_user(api_address: str, username: str) -> str:
    return f"{username}@{api_address}"


def read_config() -> dict:
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ConfigError(f"Could not read {config_path()}: {exc}. Run 'ticketforge setup' again.") from None
    if not isinstance(data, dict):  # a hand-edited or corrupted file that isn't a JSON object
        raise ConfigError(f"{config_path()} is not a valid config. Run 'ticketforge setup' again.")
    return data


def save(url: str, username: str, password: str) -> Path:
    api_address = normalize_url(url)
    try:
        _keyring().set_password(KEYRING_SERVICE, _keyring_user(api_address, username), password)
    except Exception as exc:  # no backend, locked keychain, ...
        raise ConfigError(
            f"Couldn't store the password in the OS credential store ({type(exc).__name__}). "
            "Set TICKETFORGE_USERNAME and TICKETFORGE_PASSWORD environment variables instead."
        ) from None
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"api_address": api_address, "username": username}, indent=2), encoding="utf-8")
    return path


def load_connection() -> Connection:
    cfg = read_config()
    api_address = normalize_url(os.environ["TICKETFORGE_URL"]) if os.environ.get("TICKETFORGE_URL") \
        else cfg.get("api_address", DEFAULT_API_ADDRESS)
    username = os.environ.get("TICKETFORGE_USERNAME") or cfg.get("username")
    if not username:
        raise ConfigError("TicketForge isn't configured yet. Run: python -m ticketforge setup")
    password = os.environ.get("TICKETFORGE_PASSWORD")
    if not password:
        try:
            password = _keyring().get_password(KEYRING_SERVICE, _keyring_user(api_address, username))
        except Exception:
            password = None
    if not password:
        raise ConfigError(f"No saved password for {username}. Run: python -m ticketforge setup")
    return Connection(api_address=api_address, auth=HTTPBasicAuth(username, password))


def clear() -> None:
    cfg = read_config()
    if cfg.get("username"):
        try:
            _keyring().delete_password(KEYRING_SERVICE, _keyring_user(cfg["api_address"], cfg["username"]))
        except Exception:
            pass
    config_path().unlink(missing_ok=True)

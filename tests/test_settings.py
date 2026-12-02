import json

import pytest
from requests.auth import HTTPBasicAuth

from ticketforge import settings
from ticketforge.errors import ConfigError


class FakeKeyring:
    def __init__(self, fail=False):
        self.store, self.fail = {}, fail

    def get_password(self, service, user):
        return self.store.get((service, user))

    def set_password(self, service, user, password):
        if self.fail:
            raise RuntimeError("no keyring backend")
        self.store[(service, user)] = password

    def delete_password(self, service, user):
        self.store.pop((service, user), None)


@pytest.fixture
def kr(monkeypatch, tmp_path):
    fake = FakeKeyring()
    monkeypatch.setattr(settings, "_keyring", lambda: fake)
    monkeypatch.setenv("TICKETFORGE_CONFIG_DIR", str(tmp_path))
    for var in ("TICKETFORGE_URL", "TICKETFORGE_USERNAME", "TICKETFORGE_PASSWORD"):
        monkeypatch.delenv(var, raising=False)
    return fake


def test_save_then_load_builds_basic_auth_connection(kr):
    settings.save("https://tf.test", "alice", "s3cret")
    conn = settings.load_connection()
    assert conn.api_address == "https://tf.test/api/tforge"
    assert isinstance(conn.auth, HTTPBasicAuth) and (conn.auth.username, conn.auth.password) == ("alice", "s3cret")


def test_password_never_written_to_config_file(kr, tmp_path):
    settings.save("https://tf.test", "alice", "s3cret")
    text = (tmp_path / "config.json").read_text(encoding="utf-8")
    assert "s3cret" not in text
    assert json.loads(text) == {"api_address": "https://tf.test/api/tforge", "username": "alice"}


def test_env_vars_override_saved_settings(kr, monkeypatch):
    settings.save("https://tf.test", "alice", "s3cret")
    monkeypatch.setenv("TICKETFORGE_USERNAME", "bob")
    monkeypatch.setenv("TICKETFORGE_PASSWORD", "envpw")
    conn = settings.load_connection()
    assert (conn.auth.username, conn.auth.password) == ("bob", "envpw")


def test_env_only_configuration_works_without_setup(kr, monkeypatch):
    monkeypatch.setenv("TICKETFORGE_USERNAME", "ci-bot")
    monkeypatch.setenv("TICKETFORGE_PASSWORD", "pw")
    assert settings.load_connection().api_address == settings.DEFAULT_API_ADDRESS


def test_not_configured_tells_user_to_run_setup(kr):
    with pytest.raises(ConfigError, match="setup"):
        settings.load_connection()


def test_missing_password_in_keyring_tells_user_to_run_setup(kr, tmp_path):
    settings.save("https://tf.test", "alice", "s3cret")
    kr.store.clear()
    with pytest.raises(ConfigError, match="setup"):
        settings.load_connection()


@pytest.mark.parametrize("raw, expected", [
    ("https://tf.test", "https://tf.test/api/tforge"),
    ("https://tf.test/", "https://tf.test/api/tforge"),
    ("https://tf.test/api/tforge/", "https://tf.test/api/tforge"),
    ("tf.test", "https://tf.test/api/tforge"),
])
def test_normalize_url(raw, expected):
    assert settings.normalize_url(raw) == expected


def test_rejects_plain_http_for_remote_hosts():
    with pytest.raises(ConfigError, match="HTTPS"):
        settings.normalize_url("http://tf.test")


def test_keyring_unavailable_gives_actionable_error(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "_keyring", lambda: FakeKeyring(fail=True))
    monkeypatch.setenv("TICKETFORGE_CONFIG_DIR", str(tmp_path))
    with pytest.raises(ConfigError, match="TICKETFORGE_PASSWORD"):
        settings.save("https://tf.test", "alice", "s3cret")


def test_clear_removes_config_and_password(kr, tmp_path):
    settings.save("https://tf.test", "alice", "s3cret")
    settings.clear()
    assert not (tmp_path / "config.json").exists() and kr.store == {}


def test_config_file_that_is_not_an_object_is_rejected_cleanly(kr, tmp_path):
    (tmp_path / "config.json").write_text("[]", encoding="utf-8")
    with pytest.raises(ConfigError, match="setup"):
        settings.load_connection()

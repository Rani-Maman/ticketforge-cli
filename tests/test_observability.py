"""Monitoring: structured logs of request outcomes, provider warnings, safe failure on schema changes."""

import json
import logging

import pytest
import responses

from ticketforge.actions import Integration
from ticketforge.client import ApiClient
from ticketforge.connection import BearerAuth, Connection
from ticketforge.errors import UnexpectedResponseError
from ticketforge.observability import JsonFormatter, setup_logging

BASE = "https://api.test"
LOGGER = "ticketforge"


def events(caplog, name):
    return [r for r in caplog.records if getattr(r, "event", None) == name]


@pytest.fixture
def client():
    return ApiClient(Connection(BASE, BearerAuth("SECRET")), sleep=lambda _: None)


@responses.activate
def test_each_request_logs_an_outcome_event(client, caplog):
    responses.get(f"{BASE}/x", json={}, headers={"X-Request-Id": "req-123", "X-RateLimit-Remaining": "4999",
                                                 "X-RateLimit-Limit": "5000"})
    with caplog.at_level(logging.INFO, logger=LOGGER):
        client.get("/x", params={"q": "1"})
    [rec] = events(caplog, "http_request")
    assert (rec.method, rec.status, rec.request_id) == ("GET", 200, "req-123")
    assert rec.ratelimit_remaining == "4999" and isinstance(rec.duration_ms, int)
    assert "SECRET" not in caplog.text


@responses.activate
def test_warns_once_when_rate_limit_nearly_exhausted(client, caplog):
    for remaining in ("5", "4"):
        responses.get(f"{BASE}/x", json={}, headers={"X-RateLimit-Remaining": remaining, "X-RateLimit-Limit": "60"})
    with caplog.at_level(logging.INFO, logger=LOGGER):
        client.get("/x")
        client.get("/x")
    assert len(events(caplog, "ratelimit_low")) == 1


@responses.activate
def test_warns_when_provider_deprecates_endpoint(client, caplog):
    responses.get(f"{BASE}/old", json={}, headers={"Deprecation": "true", "Sunset": "Wed, 01 Jul 2027 00:00:00 GMT"})
    with caplog.at_level(logging.INFO, logger=LOGGER):
        client.get("/old")
    [rec] = events(caplog, "api_deprecation")
    assert rec.sunset.startswith("Wed, 01 Jul 2027")


demo = Integration("Demo", BASE, test_connection=lambda c: "ok")


@demo.action("get_thing", "Get thing", "")
def get_thing(client):
    return {"name": client.get("/thing")["name"]}  # breaks if the provider renames "name"


@responses.activate
def test_schema_change_fails_safely_and_is_logged(client, caplog):
    responses.get(f"{BASE}/thing", json={"display_name": "renamed field"})
    with caplog.at_level(logging.INFO, logger=LOGGER):
        with pytest.raises(UnexpectedResponseError, match="unexpected"):
            demo.get("get_thing")(client, {})
    [rec] = events(caplog, "action_completed")
    assert rec.outcome == "error" and rec.error_type == "UnexpectedResponseError"


@responses.activate
def test_successful_action_logs_outcome_and_count(client, caplog):
    responses.get(f"{BASE}/thing", json={"name": "x"})
    with caplog.at_level(logging.INFO, logger=LOGGER):
        demo.get("get_thing")(client, {})
    [rec] = events(caplog, "action_completed")
    assert rec.outcome == "ok" and rec.action == "get_thing"


def test_json_formatter_emits_one_parseable_line_with_fields():
    record = logging.LogRecord(LOGGER, logging.INFO, __file__, 1, "GET %s", ("/x",), None)
    record.event, record.status = "http_request", 200
    line = JsonFormatter().format(record)
    data = json.loads(line)
    assert data["msg"] == "GET /x" and data["event"] == "http_request" and data["status"] == 200
    assert "run_id" in data and "ts" in data and "\n" not in line


def test_setup_logging_writes_json_lines_to_file(tmp_path):
    path = setup_logging(verbose=False, log_file=str(tmp_path / "logs" / "cli.log"))
    try:
        logging.getLogger(f"{LOGGER}.test").info("hello", extra={"event": "test_event"})
        for h in logging.getLogger(LOGGER).handlers:
            h.flush()
        data = json.loads(path.read_text(encoding="utf-8").strip().splitlines()[-1])
        assert data["event"] == "test_event"
    finally:
        setup_logging(verbose=False, log_file="none")


def test_unexpected_bug_gives_short_message_and_exit_1(capsys, monkeypatch):
    from ticketforge.cli import main

    monkeypatch.setenv("TICKETFORGE_USERNAME", "u")
    monkeypatch.setenv("TICKETFORGE_PASSWORD", "p")

    buggy = Integration("Buggy", BASE, test_connection=lambda c: "ok")

    @buggy.action("boom", "Boom", "")
    def boom(client):
        return 1 / 0

    assert main(["boom"], integration=buggy) == 1
    err = capsys.readouterr().err
    assert "this is a bug" in err and "Traceback" not in err


def test_logging_can_be_disabled():
    assert setup_logging(verbose=False, log_file="none") is None

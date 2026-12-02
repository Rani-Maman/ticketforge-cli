"""Security behaviour: untrusted API data, secrets in logs/URLs."""

import logging

import responses

from ticketforge.cli import render, show_error
from ticketforge.client import ApiClient, redact_url
from ticketforge.config import connection_from_env
from ticketforge.connection import Connection, QueryParamAuth
from ticketforge.errors import ApiError

BASE = "https://api.test"


def test_api_data_cannot_inject_terminal_markup(capsys):
    # A malicious/odd value from the API must be printed literally, not crash or render as a link.
    render([{"title": "innocent [/] [link=https://evil.test]click[/link]"}])
    render({"name": "[bold red]fake warning[/]"})
    out = capsys.readouterr().out
    assert "[/]" in out and "[link=https://evil.test]" in out and "[bold red]" in out


def test_api_error_message_cannot_inject_markup(capsys):
    show_error(ApiError("Request rejected (400): [/] bad"))
    assert "[/] bad" in capsys.readouterr().err


def test_redact_url_masks_secret_query_params():
    url = "https://api.test/x?q=python&api_key=SECRET&page=2&token=T0K"
    redacted = redact_url(url)
    assert "SECRET" not in redacted and "T0K" not in redacted
    assert "q=python" in redacted and "page=2" in redacted


@responses.activate
def test_query_param_auth_sends_key_but_never_logs_it(caplog):
    responses.get(f"{BASE}/x", json={"ok": True})
    client = ApiClient(Connection(BASE, QueryParamAuth("key", "SECRET")))
    with caplog.at_level(logging.DEBUG, logger="ticketforge"):
        client.get("/x", params={"q": "1"})
    assert "key=SECRET" in responses.calls[0].request.url
    assert "SECRET" not in caplog.text


@responses.activate
def test_secret_echoed_in_pagination_link_is_not_logged(caplog):
    responses.get(f"{BASE}/items", json=[1], headers={"Link": f'<{BASE}/items/p2?api_key=SECRET>; rel="next"'})
    responses.get(f"{BASE}/items/p2", json=[2])
    client = ApiClient(Connection(BASE))
    with caplog.at_level(logging.DEBUG, logger="ticketforge"):
        assert list(client.paginate("/items")) == [1, 2]
    assert "SECRET" not in caplog.text


def test_query_auth_from_env():
    conn = connection_from_env("https://api.test", env={"AUTH_TYPE": "query", "API_TOKEN": "k", "API_KEY_PARAM": "key"})
    assert isinstance(conn.auth, QueryParamAuth)
    assert "k" not in repr(conn.auth).replace("key", "")

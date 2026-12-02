import pytest
import requests
import responses

from ticketforge.client import ApiClient, cursor_next
from ticketforge.connection import BearerAuth, Connection
from ticketforge.errors import (
    ApiError,
    AuthError,
    ConfigError,
    ForbiddenError,
    NetworkError,
    NotFoundError,
    RateLimitError,
)

BASE = "https://api.test"


@pytest.fixture
def sleeps():
    return []


@pytest.fixture
def client(sleeps):
    return ApiClient(Connection(BASE, BearerAuth("secret")), sleep=sleeps.append, backoff_base=0.01)


@responses.activate
def test_sends_bearer_token_and_parses_json(client):
    responses.get(f"{BASE}/me", json={"login": "rani"})
    assert client.get("/me") == {"login": "rani"}
    assert responses.calls[0].request.headers["Authorization"] == "Bearer secret"


@responses.activate
def test_429_honours_retry_after(client, sleeps):
    responses.get(f"{BASE}/x", status=429, headers={"Retry-After": "2"})
    responses.get(f"{BASE}/x", json={"ok": True})
    assert client.get("/x") == {"ok": True}
    assert sleeps == [2.0]


@responses.activate
def test_rate_limit_wait_too_long_raises_instead_of_hanging(client):
    responses.get(f"{BASE}/x", status=429, headers={"Retry-After": "3600"})
    with pytest.raises(RateLimitError) as info:
        client.get("/x")
    assert info.value.retry_after == 3600


@responses.activate
def test_5xx_retried_then_gives_up(client, sleeps):
    for _ in range(4):
        responses.get(f"{BASE}/x", status=503, json={"message": "down"})
    with pytest.raises(ApiError, match="server error"):
        client.get("/x")
    assert len(sleeps) == 3  # max_retries


@responses.activate
def test_post_is_not_retried_on_5xx(client, sleeps):
    responses.post(f"{BASE}/x", status=500)
    with pytest.raises(ApiError):
        client.post("/x", json={})
    assert sleeps == [] and len(responses.calls) == 1


@responses.activate
def test_network_errors_become_network_error(client):
    responses.get(f"{BASE}/x", body=requests.ConnectionError("boom"))
    with pytest.raises(NetworkError):
        client.get("/x")


@pytest.mark.parametrize("status, headers, error", [
    (401, {}, AuthError),
    (403, {}, ForbiddenError),
    (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "99999999999"}, RateLimitError),
    (404, {}, NotFoundError),
    (422, {}, ApiError),
])
@responses.activate
def test_status_mapping(client, status, headers, error):
    responses.get(f"{BASE}/x", status=status, headers=headers, json={"message": "nope"})
    with pytest.raises(error, match="nope|Rate limited"):
        client.get("/x")


@responses.activate
def test_link_header_pagination_respects_limit(client):
    responses.get(f"{BASE}/items", json=[1, 2], headers={"Link": f'<{BASE}/items/p2>; rel="next"'})
    responses.get(f"{BASE}/items/p2", json=[3, 4], headers={"Link": f'<{BASE}/items/p3>; rel="next"'})
    assert list(client.paginate("/items", limit=3)) == [1, 2, 3]
    assert len(responses.calls) == 2  # never fetched page 3


@responses.activate
def test_cursor_pagination(client):
    responses.get(f"{BASE}/items", json={"data": [1], "meta": {"next": "c2"}},
                  match=[responses.matchers.query_param_matcher({})])
    responses.get(f"{BASE}/items", json={"data": [2], "meta": {"next": None}},
                  match=[responses.matchers.query_param_matcher({"cursor": "c2"})])
    items = client.paginate("/items", items=lambda b: b["data"], next_page=cursor_next("meta.next", "cursor"))
    assert list(items) == [1, 2]


@responses.activate
def test_refuses_to_follow_next_link_to_other_host(client):
    responses.get(f"{BASE}/items", json=[1], headers={"Link": '<https://evil.test/steal>; rel="next"'})
    with pytest.raises(ConfigError, match="Refusing"):
        list(client.paginate("/items"))


def test_allowlist_respects_base_path():
    conn = Connection("https://host.test/api/v3")
    assert conn.allows("https://host.test/api/v3/repos")
    assert not conn.allows("https://host.test/api/v30/repos")
    assert not conn.allows("https://host.test/other")


def test_invalid_api_address():
    with pytest.raises(ConfigError):
        Connection("api.github.com")


def test_token_not_in_repr():
    assert "secret" not in repr(Connection(BASE, BearerAuth("secret")))


# --- TicketForge-style APIs: everything is HTTP 400, the real meaning is in {"err": "<code>"}
@pytest.mark.parametrize("code, error", [
    ("not_found", NotFoundError),
    ("forbidden", ForbiddenError),
    ("unauthorized", AuthError),
    ("invalid_input", ApiError),
])
@responses.activate
def test_error_code_in_body_wins_over_status(client, code, error):
    responses.get(f"{BASE}/x", status=400, json={"err": code, "message": "api says why", "retryable": False})
    with pytest.raises(error, match="api says why") as info:
        client.get("/x")
    assert type(info.value) is error
    assert info.value.code == code


@responses.activate
def test_iso_ratelimit_reset_is_understood(client, sleeps):
    from datetime import datetime, timedelta, timezone
    reset = (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat().replace("+00:00", "Z")
    responses.get(f"{BASE}/x", status=429, headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": reset})
    responses.get(f"{BASE}/x", json={"ok": True})
    assert client.get("/x") == {"ok": True}
    assert 3 <= sleeps[0] <= 6

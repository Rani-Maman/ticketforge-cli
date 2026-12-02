"""Shared fixtures that make the TDD loop fast.

    def test_something(api, run_action):
        api.get("https://api.example.com/things/1", json={...})        # 1. fake the API
        result = run_action(my_integration, "get_thing", id="1")        # 2. run the action like a user would
        assert result == {...}                                          # 3. assert on what the user sees
"""

import pytest
import responses

from ticketforge.client import ApiClient
from ticketforge.connection import BearerAuth, Connection


@pytest.fixture(autouse=True)
def no_log_file(monkeypatch):
    """Tests that call main() must not write into the real logs/ folder."""
    monkeypatch.setenv("LOG_FILE", "none")


@pytest.fixture
def api():
    """Mocked HTTP. Fails the test if a registered response was never requested."""
    with responses.RequestsMock(assert_all_requests_are_fired=True) as rsps:
        yield rsps


@pytest.fixture
def run_action():
    """Run an action end-to-end through input parsing, exactly as the CLI does (no sleeping on retries)."""

    def _run(integration, action_name, /, **raw_inputs):  # positional-only: an action input may be called "name"
        conn = Connection(integration.default_api_address, BearerAuth("test-token"))
        client = ApiClient(conn, sleep=lambda _: None)
        action = integration.get(action_name)
        values = action.parse_inputs({k: str(v) for k, v in raw_inputs.items()})
        return action(client, values)

    return _run

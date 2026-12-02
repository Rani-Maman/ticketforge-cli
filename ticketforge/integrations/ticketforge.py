"""TicketForge actions (API reverse-engineered from the web app; see README "API notes")."""

from __future__ import annotations

from ..actions import Integration
from ..client import ApiClient

DEFAULT_APP_URL = "https://integrations-assignment-ticketforge.vercel.app"
API_PREFIX = "/api/tforge"


def test_connection(client: ApiClient) -> str:
    client.get("/workitems/mine", params={"limit": 1})
    return "Connected to TicketForge"


ticketforge = Integration(
    name="TicketForge",
    default_api_address=DEFAULT_APP_URL + API_PREFIX,
    test_connection=test_connection,
)

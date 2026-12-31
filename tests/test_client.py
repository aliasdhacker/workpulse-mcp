"""Retry behaviour of the WorkPulse HTTP client (no live WorkPulse calls)."""

import httpx
import pytest
import respx

from workpulse_mcp.auth import AuthManager
from workpulse_mcp.client import APIError, WorkPulseClient

BASE = "http://workpulse.test"


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    async def _sleep(_seconds):
        return None

    monkeypatch.setattr("workpulse_mcp.client.asyncio.sleep", _sleep)


@pytest.fixture
async def client():
    c = WorkPulseClient(BASE)
    yield c
    await c.close()


@pytest.mark.parametrize("outcome", [
    httpx.ReadTimeout("slow"),
    httpx.ReadError("reset"),
    httpx.RemoteProtocolError("Server disconnected without sending a response."),
    httpx.Response(504, text="gateway timeout"),
])
async def test_create_is_not_resent_when_server_may_have_saved_it(client, outcome):
    ok = httpx.Response(201, json={"id": 2})
    with respx.mock as mock:
        route = mock.post(f"{BASE}/api/expenses").mock(side_effect=[outcome, ok])
        with pytest.raises(APIError, match="may have been saved"):
            await client.post("/api/expenses", body={"amount": 10})
    assert route.call_count == 1


@pytest.mark.parametrize("error", [
    httpx.ConnectError("refused"),
    httpx.ConnectTimeout("slow"),
    httpx.PoolTimeout("busy"),
])
async def test_create_is_retried_when_request_was_never_sent(client, error):
    with respx.mock as mock:
        route = mock.post(f"{BASE}/api/expenses").mock(
            side_effect=[error, httpx.Response(201, json={"id": 1})]
        )
        assert await client.post("/api/expenses", body={}) == {"id": 1}
    assert route.call_count == 2


@pytest.mark.parametrize("method", ["get", "put", "delete"])
async def test_repeatable_requests_are_still_retried(client, method):
    with respx.mock as mock:
        route = mock.route(method=method.upper(), url=f"{BASE}/api/expenses/1").mock(
            side_effect=[httpx.ReadTimeout("slow"), httpx.Response(200, json={"id": 1})]
        )
        assert await getattr(client, method)("/api/expenses/1") == {"id": 1}
    assert route.call_count == 2


@pytest.mark.parametrize("method", ["get", "put", "delete"])
async def test_dropped_connection_is_retried_then_reported(client, method):
    with respx.mock as mock:
        route = mock.route(method=method.upper(), url=f"{BASE}/api/expenses/1").mock(
            side_effect=httpx.RemoteProtocolError("Server disconnected")
        )
        with pytest.raises(APIError, match="after 3 attempts"):
            await getattr(client, method)("/api/expenses/1")
    assert route.call_count == 3


async def test_login_is_still_retried(client):
    with respx.mock as mock:
        route = mock.post(f"{BASE}/api/auth/login").mock(
            side_effect=[httpx.Response(502), httpx.Response(200, json={"token": "t"})]
        )
        await AuthManager(client).login("u", "p")
    assert route.call_count == 2

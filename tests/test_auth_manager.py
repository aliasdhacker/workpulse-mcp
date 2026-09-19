"""Tests for AuthManager: WorkPulse JWT login, expiry detection, refresh and re-login."""

from datetime import datetime, timedelta, timezone

import httpx
import pytest
import respx

from workpulse_mcp.auth import AuthError, AuthManager
from workpulse_mcp.client import WorkPulseClient

BASE = "http://workpulse.test:8080"


@pytest.fixture
async def client():
    c = WorkPulseClient(BASE, max_retries=1)
    yield c
    await c.close()


# --------------------------------------------------------------------------- #
# Expiry logic (pure, no network)
# --------------------------------------------------------------------------- #


def test_not_authenticated_initially(client):
    auth = AuthManager(client)
    assert not auth.is_authenticated()
    assert auth.is_token_expired()  # no expiry known => treat as expired


def test_store_tokens_with_expires_in(client):
    auth = AuthManager(client)
    auth._store_tokens({"access_token": "abc", "refresh_token": "r1", "expires_in": 3600})
    assert auth.is_authenticated()
    assert not auth.is_token_expired()
    assert auth._refresh_token == "r1"
    assert client._access_token == "abc"
    remaining = auth._expires_at - datetime.now(timezone.utc)
    assert timedelta(minutes=59) < remaining <= timedelta(hours=1)


def test_store_tokens_with_workpulse_shape(client):
    """WorkPulse's LoginResponse uses token / refreshToken / expiresAt (ISO-8601)."""
    auth = AuthManager(client)
    future = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat().replace("+00:00", "Z")
    auth._store_tokens({"token": "jwt-1", "refreshToken": "ref-1", "expiresAt": future})
    assert not auth.is_token_expired()
    assert auth._refresh_token == "ref-1"
    assert client._headers()["Authorization"] == "Bearer jwt-1"


def test_store_tokens_defaults_to_one_hour_when_no_expiry(client):
    auth = AuthManager(client)
    auth._store_tokens({"accessToken": "x"})
    assert not auth.is_token_expired()
    assert auth._expires_at - datetime.now(timezone.utc) <= timedelta(hours=1)


def test_store_tokens_bad_expires_at_falls_back(client):
    auth = AuthManager(client)
    auth._store_tokens({"token": "x", "expiresAt": "not-a-date"})
    assert not auth.is_token_expired()


def test_store_tokens_without_access_token_raises(client):
    auth = AuthManager(client)
    with pytest.raises(AuthError):
        auth._store_tokens({"refresh_token": "only"})
    assert not auth.is_authenticated()


def test_token_expired_uses_30s_safety_margin(client):
    auth = AuthManager(client)
    auth._store_tokens({"token": "x", "expires_in": 3600})
    # 20 seconds left: inside the 30s margin => expired
    auth._expires_at = datetime.now(timezone.utc) + timedelta(seconds=20)
    assert auth.is_token_expired()
    # 45 seconds left: outside margin => still valid
    auth._expires_at = datetime.now(timezone.utc) + timedelta(seconds=45)
    assert not auth.is_token_expired()
    # already past
    auth._expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    assert auth.is_token_expired()


# --------------------------------------------------------------------------- #
# Network flows (mocked with respx)
# --------------------------------------------------------------------------- #


@respx.mock
async def test_login_success(client):
    route = respx.post(f"{BASE}/api/auth/login").mock(
        return_value=httpx.Response(200, json={"token": "t1", "refreshToken": "r1", "expiresAt": None})
    )
    auth = AuthManager(client)
    await auth.login("alice", "secret")
    assert route.called
    sent = route.calls.last.request
    assert b'"username":"alice"' in sent.content.replace(b" ", b"")
    assert auth.is_authenticated()
    assert client._access_token == "t1"


@respx.mock
async def test_login_failure_raises_auth_error(client):
    respx.post(f"{BASE}/api/auth/login").mock(return_value=httpx.Response(401, json={"message": "bad creds"}))
    auth = AuthManager(client)
    with pytest.raises(AuthError, match="Login failed"):
        await auth.login("alice", "wrong")
    assert not auth.is_authenticated()


@respx.mock
async def test_ensure_authenticated_refreshes_expired_token(client):
    respx.post(f"{BASE}/api/auth/login").mock(
        return_value=httpx.Response(200, json={"token": "t1", "refreshToken": "r1", "expires_in": 3600})
    )
    refresh = respx.post(f"{BASE}/api/auth/refresh").mock(
        return_value=httpx.Response(200, json={"token": "t2", "refreshToken": "r2", "expires_in": 3600})
    )
    auth = AuthManager(client)
    await auth.login("alice", "secret")

    # Not expired: no refresh call
    await auth.ensure_authenticated()
    assert not refresh.called

    # Force expiry
    auth._expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
    await auth.ensure_authenticated()
    assert refresh.called
    assert b'"refresh_token":"r1"' in refresh.calls.last.request.content.replace(b" ", b"")
    assert client._access_token == "t2"
    assert auth._refresh_token == "r2"
    assert not auth.is_token_expired()


@respx.mock
async def test_refresh_failure_falls_back_to_relogin(client):
    login = respx.post(f"{BASE}/api/auth/login").mock(
        side_effect=[
            httpx.Response(200, json={"token": "t1", "refreshToken": "r1", "expires_in": 3600}),
            httpx.Response(200, json={"token": "t3", "refreshToken": "r3", "expires_in": 3600}),
        ]
    )
    respx.post(f"{BASE}/api/auth/refresh").mock(return_value=httpx.Response(401, json={"message": "expired"}))

    auth = AuthManager(client)
    await auth.login("alice", "secret")
    auth._expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
    await auth.ensure_authenticated()

    assert login.call_count == 2
    assert client._access_token == "t3"


@respx.mock
async def test_ensure_authenticated_without_credentials_raises(client):
    auth = AuthManager(client)
    with pytest.raises(AuthError, match="Not authenticated"):
        await auth.ensure_authenticated()

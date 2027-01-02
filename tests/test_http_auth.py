"""Tests for the HTTP-transport bearer auth: verifiers, env factory, and the SDK middleware wiring."""

import time

import httpx
import pytest
import respx
from pydantic import AnyHttpUrl

from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer

from workpulse_mcp.http_auth import (
    AuthConfigError,
    IntrospectionTokenVerifier,
    JWTTokenVerifier,
    StaticTokenVerifier,
    build_auth_from_env,
)

RESOURCE = "http://127.0.0.1:8888/mcp"
ISSUER = "https://auth.example.com"
JWKS_URL = f"{ISSUER}/.well-known/jwks.json"
TOKEN = "dev-token-0123456789abcdef"


# --------------------------------------------------------------------------- #
# StaticTokenVerifier
# --------------------------------------------------------------------------- #


async def test_static_verifier_accepts_exact_token():
    v = StaticTokenVerifier(TOKEN, resource=RESOURCE, scopes=["workpulse:write"])
    info = await v.verify_token(TOKEN)
    assert info is not None
    assert info.resource == RESOURCE
    assert info.scopes == ["workpulse:write"]


async def test_static_verifier_rejects_wrong_or_empty_token():
    v = StaticTokenVerifier(TOKEN, resource=RESOURCE)
    assert await v.verify_token(TOKEN + "x") is None
    assert await v.verify_token(TOKEN[:-1]) is None
    assert await v.verify_token("") is None


def test_static_verifier_refuses_short_token():
    with pytest.raises(AuthConfigError):
        StaticTokenVerifier("short", resource=RESOURCE)


# --------------------------------------------------------------------------- #
# JWTTokenVerifier
# --------------------------------------------------------------------------- #


@pytest.fixture
def jwks_route(rsa_keypair):
    with respx.mock(assert_all_called=False) as mock:
        mock.get(JWKS_URL).mock(return_value=httpx.Response(200, json=rsa_keypair["jwks"]))
        mock.get(f"{ISSUER}/.well-known/oauth-authorization-server").mock(
            return_value=httpx.Response(200, json={"issuer": ISSUER, "jwks_uri": JWKS_URL})
        )
        yield mock


async def test_jwt_verifier_accepts_valid_token(jwks_route, make_jwt, monkeypatch):
    v = JWTTokenVerifier(issuer=ISSUER, audience=RESOURCE, jwks_url=JWKS_URL)
    _patch_pyjwk_client(monkeypatch, jwks_route)
    info = await v.verify_token(make_jwt())
    assert info is not None
    assert info.subject == "user-42"
    assert info.client_id == "claude-desktop"
    assert info.scopes == ["workpulse:read", "workpulse:write"]
    assert info.resource == RESOURCE
    assert info.expires_at and info.expires_at > int(time.time())


async def test_jwt_verifier_discovers_jwks_from_issuer(jwks_route, make_jwt, monkeypatch):
    v = JWTTokenVerifier(issuer=ISSUER, audience=RESOURCE)  # no jwks_url
    _patch_pyjwk_client(monkeypatch, jwks_route)
    assert await v.verify_token(make_jwt()) is not None
    assert v._jwks_url == JWKS_URL


@pytest.mark.parametrize(
    "bad_claims",
    [
        {"aud": "http://other.example/mcp"},
        {"iss": "https://evil.example.com"},
        {"exp": int(time.time()) - 120},
        {"aud": None},
        {"exp": None},
    ],
    ids=["wrong-aud", "wrong-iss", "expired", "missing-aud", "missing-exp"],
)
async def test_jwt_verifier_rejects_bad_claims(jwks_route, make_jwt, monkeypatch, bad_claims):
    v = JWTTokenVerifier(issuer=ISSUER, audience=RESOURCE, jwks_url=JWKS_URL)
    _patch_pyjwk_client(monkeypatch, jwks_route)
    assert await v.verify_token(make_jwt(**bad_claims)) is None


async def test_jwt_verifier_rejects_garbage(jwks_route, monkeypatch):
    v = JWTTokenVerifier(issuer=ISSUER, audience=RESOURCE, jwks_url=JWKS_URL)
    _patch_pyjwk_client(monkeypatch, jwks_route)
    assert await v.verify_token("not.a.jwt") is None
    assert await v.verify_token("") is None


async def test_jwt_verifier_rejects_unsigned_alg_none(jwks_route, monkeypatch):
    import jwt as pyjwt

    v = JWTTokenVerifier(issuer=ISSUER, audience=RESOURCE, jwks_url=JWKS_URL)
    _patch_pyjwk_client(monkeypatch, jwks_route)
    now = int(time.time())
    forged = pyjwt.encode(
        {"iss": ISSUER, "aud": RESOURCE, "sub": "x", "exp": now + 600},
        key="",
        algorithm="none",
        headers={"kid": "test-key-1"},
    )
    assert await v.verify_token(forged) is None


def _patch_pyjwk_client(monkeypatch, respx_mock):
    """PyJWKClient fetches JWKS with urllib, which respx does not intercept.

    Route the fetch through httpx so the mocked JWKS document is used.
    """
    import jwt

    def fetch_data(self):
        r = httpx.get(self.uri)
        r.raise_for_status()
        return r.json()

    monkeypatch.setattr(jwt.PyJWKClient, "fetch_data", fetch_data)


# --------------------------------------------------------------------------- #
# IntrospectionTokenVerifier
# --------------------------------------------------------------------------- #

INTROSPECT = f"{ISSUER}/oauth2/introspect"


@respx.mock
async def test_introspection_accepts_active_token():
    route = respx.post(INTROSPECT).mock(
        return_value=httpx.Response(
            200,
            json={"active": True, "aud": [RESOURCE], "sub": "u1", "client_id": "c1", "scope": "workpulse:write",
                  "exp": int(time.time()) + 300},
        )
    )
    v = IntrospectionTokenVerifier(INTROSPECT, audience=RESOURCE, client_id="rs", client_secret="s3cret")
    info = await v.verify_token("opaque-token")
    assert info is not None and info.subject == "u1" and info.scopes == ["workpulse:write"]
    req = route.calls.last.request
    assert req.headers["Authorization"].startswith("Basic ")
    assert b"token=opaque-token" in req.content


@respx.mock
@pytest.mark.parametrize(
    "payload",
    [
        {"active": False},
        {"active": True, "aud": "http://other/mcp"},
        {"active": True, "aud": RESOURCE, "exp": int(time.time()) - 10},
    ],
    ids=["inactive", "wrong-aud", "expired"],
)
async def test_introspection_rejects(payload):
    respx.post(INTROSPECT).mock(return_value=httpx.Response(200, json=payload))
    v = IntrospectionTokenVerifier(INTROSPECT, audience=RESOURCE)
    assert await v.verify_token("opaque-token") is None


@respx.mock
async def test_introspection_fails_closed_on_server_error():
    respx.post(INTROSPECT).mock(return_value=httpx.Response(500))
    v = IntrospectionTokenVerifier(INTROSPECT, audience=RESOURCE)
    assert await v.verify_token("opaque-token") is None


# --------------------------------------------------------------------------- #
# build_auth_from_env
# --------------------------------------------------------------------------- #


def test_env_factory_fails_closed_without_config():
    with pytest.raises(AuthConfigError, match="requires authentication"):
        build_auth_from_env({})


def test_env_factory_none_mode_is_explicit_only():
    cfg = build_auth_from_env({"MCP_AUTH_MODE": "none"})
    assert not cfg.enabled and cfg.auth_settings is None


def test_env_factory_static_mode_autodetect():
    cfg = build_auth_from_env({"MCP_BEARER_TOKEN": TOKEN, "MCP_HOST": "0.0.0.0", "MCP_PORT": "9000"})
    assert cfg.mode == "static"
    assert isinstance(cfg.token_verifier, StaticTokenVerifier)
    assert str(cfg.auth_settings.resource_server_url) == "http://localhost:9000/mcp"
    assert cfg.auth_settings.validate_token_resource is True


def test_env_factory_jwt_mode():
    cfg = build_auth_from_env({
        "MCP_OAUTH_ISSUER": ISSUER,
        "MCP_RESOURCE_URL": "https://mcp.example.com/mcp",
        "MCP_OAUTH_REQUIRED_SCOPES": "workpulse:write, workpulse:read",
    })
    assert cfg.mode == "jwt"
    assert isinstance(cfg.token_verifier, JWTTokenVerifier)
    assert cfg.token_verifier.audience == "https://mcp.example.com/mcp"
    assert str(cfg.auth_settings.issuer_url) == ISSUER
    assert cfg.auth_settings.required_scopes == ["workpulse:write", "workpulse:read"]


def test_env_factory_jwt_requires_issuer():
    with pytest.raises(AuthConfigError, match="MCP_OAUTH_ISSUER"):
        build_auth_from_env({"MCP_AUTH_MODE": "jwt"})


def test_env_factory_introspection_mode():
    cfg = build_auth_from_env({
        "MCP_OAUTH_ISSUER": ISSUER,
        "MCP_OAUTH_INTROSPECTION_URL": INTROSPECT,
        "MCP_OAUTH_CLIENT_ID": "rs",
        "MCP_OAUTH_CLIENT_SECRET": "x",
    })
    assert cfg.mode == "introspection"
    assert isinstance(cfg.token_verifier, IntrospectionTokenVerifier)


def test_env_factory_rejects_unknown_mode():
    with pytest.raises(AuthConfigError, match="MCP_AUTH_MODE"):
        build_auth_from_env({"MCP_AUTH_MODE": "magic"})


# --------------------------------------------------------------------------- #
# SDK middleware wiring: real MCPServer streamable-http app behind bearer auth
# --------------------------------------------------------------------------- #


@pytest.fixture
def protected_app():
    """A minimal MCPServer wired exactly like server.py does it, minus WorkPulse."""
    verifier = StaticTokenVerifier(TOKEN, resource=RESOURCE, scopes=["workpulse:write"])
    settings = AuthSettings(
        issuer_url=AnyHttpUrl(ISSUER),
        resource_server_url=AnyHttpUrl(RESOURCE),
        required_scopes=["workpulse:write"],
        validate_token_resource=True,
    )
    server = MCPServer("test", token_verifier=verifier, auth=settings)

    @server.tool()
    def ping() -> str:
        return "pong"

    app = server.streamable_http_app(streamable_http_path="/mcp", host="127.0.0.1")
    return server, app


INIT_BODY = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "pytest", "version": "0"}},
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def _client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8888")


async def test_middleware_401_without_token(protected_app):
    _, app = protected_app
    async with _client(app) as c:
        r = await c.post("/mcp", json=INIT_BODY, headers=MCP_HEADERS)
    assert r.status_code == 401
    www = r.headers["www-authenticate"]
    assert www.startswith("Bearer ")
    # RFC 6750 section 3.1: no error code in the challenge when no token was sent (mcp 2.4.0+)
    assert "error" not in www
    assert f'resource_metadata="http://127.0.0.1:8888/.well-known/oauth-protected-resource/mcp"' in www
    assert r.json()["error"] == "invalid_token"


async def test_middleware_401_with_wrong_token(protected_app):
    _, app = protected_app
    async with _client(app) as c:
        r = await c.post("/mcp", json=INIT_BODY, headers={**MCP_HEADERS, "Authorization": "Bearer wrong-token-000000"})
    assert r.status_code == 401
    assert 'error="invalid_token"' in r.headers["www-authenticate"]


async def test_middleware_403_when_scope_missing():
    verifier = StaticTokenVerifier(TOKEN, resource=RESOURCE, scopes=[])  # token carries no scopes
    settings = AuthSettings(
        issuer_url=AnyHttpUrl(ISSUER), resource_server_url=AnyHttpUrl(RESOURCE),
        required_scopes=["workpulse:write"], validate_token_resource=True,
    )
    app = MCPServer("t", token_verifier=verifier, auth=settings).streamable_http_app(host="127.0.0.1")
    async with _client(app) as c:
        r = await c.post("/mcp", json=INIT_BODY, headers={**MCP_HEADERS, "Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 403
    assert 'error="insufficient_scope"' in r.headers["www-authenticate"]


async def test_middleware_200_with_valid_token(protected_app):
    server, app = protected_app
    async with server.session_manager.run():
        async with _client(app) as c:
            r = await c.post("/mcp", json=INIT_BODY, headers={**MCP_HEADERS, "Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200, r.text
    assert "mcp-session-id" in r.headers
    body = r.text
    assert '"serverInfo"' in body and '"test"' in body


async def test_protected_resource_metadata_is_public(protected_app):
    _, app = protected_app
    async with _client(app) as c:
        r = await c.get("/.well-known/oauth-protected-resource/mcp")
    assert r.status_code == 200
    meta = r.json()
    assert meta["resource"].rstrip("/") == RESOURCE
    assert [u.rstrip("/") for u in meta["authorization_servers"]] == [ISSUER]
    assert meta["scopes_supported"] == ["workpulse:write"]
    assert "header" in meta["bearer_methods_supported"]

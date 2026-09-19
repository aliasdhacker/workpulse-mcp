"""Smoke tests for the assembled server module (stdio mode)."""

import importlib
import sys

import pytest

EXPECTED_TOOLS = {
    # expenses
    "create_expense", "list_expenses",
    # invoices
    "create_invoice", "generate_invoice", "list_invoices",
    # contracts
    "create_contract", "list_contracts",
    # lookups
    "list_clients", "list_projects",
    # batches
    "start_batch", "list_batches", "rollback_batch",
    # receipts / OCR
    "process_document", "process_documents_folder",
}


@pytest.fixture
def fresh_server(monkeypatch):
    """Import workpulse_mcp.server with a clean env so module-level config is deterministic."""
    for key in list(sys.modules):
        if key.startswith("workpulse_mcp"):
            del sys.modules[key]
    for var in ("MCP_TRANSPORT", "MCP_BEARER_TOKEN", "MCP_AUTH_MODE", "MCP_OAUTH_ISSUER"):
        monkeypatch.delenv(var, raising=False)

    def _import():
        return importlib.import_module("workpulse_mcp.server")

    yield _import
    for key in list(sys.modules):
        if key.startswith("workpulse_mcp"):
            del sys.modules[key]


def test_all_fourteen_tools_registered(fresh_server):
    server = fresh_server()
    names = {t.name for t in server.mcp._tool_manager.list_tools()}
    assert names == EXPECTED_TOOLS
    assert len(names) == 14
    assert server._http_auth is None  # stdio: no HTTP auth configured


def test_http_transport_without_auth_refuses_to_import(fresh_server, monkeypatch):
    monkeypatch.setenv("MCP_TRANSPORT", "streamable-http")
    from workpulse_mcp.http_auth import AuthConfigError

    with pytest.raises(AuthConfigError):
        fresh_server()


def test_http_transport_with_static_token_builds_protected_app(fresh_server, monkeypatch):
    monkeypatch.setenv("MCP_TRANSPORT", "streamable-http")
    monkeypatch.setenv("MCP_BEARER_TOKEN", "dev-token-0123456789abcdef")
    server = fresh_server()
    assert server._http_auth.mode == "static"
    app = server.mcp.streamable_http_app(host="127.0.0.1")
    paths = {r.path for r in app.routes}
    assert "/mcp" in paths
    assert "/.well-known/oauth-protected-resource/mcp" in paths


TOKEN = "dev-token-0123456789abcdef"
WP = "http://workpulse.test:8080"
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def _rpc(id_, method, params=None):
    return {"jsonrpc": "2.0", "id": id_, "method": method, "params": params or {}}


async def test_end_to_end_streamable_http_with_mocked_workpulse(fresh_server, monkeypatch, tmp_path):
    """Full stack: real server module, real SDK auth middleware, WorkPulse login mocked.

    The lifespan (WorkPulse login) runs when the session manager starts, so
    this is the closest we can get to a live start-up without a WorkPulse API.
    """
    import httpx
    import respx

    monkeypatch.setenv("MCP_TRANSPORT", "streamable-http")
    monkeypatch.setenv("MCP_BEARER_TOKEN", TOKEN)
    monkeypatch.setenv("MCP_HOST", "127.0.0.1")
    monkeypatch.setenv("MCP_PORT", "8888")
    monkeypatch.setenv("WORKPULSE_API_URL", WP)
    monkeypatch.setenv("WORKPULSE_USERNAME", "svc-user")
    monkeypatch.setenv("WORKPULSE_PASSWORD", "svc-pass")
    monkeypatch.setenv("WORKPULSE_MCP_DATA_DIR", str(tmp_path))

    server = fresh_server()
    app = server.mcp.streamable_http_app(host="127.0.0.1")

    with respx.mock(assert_all_called=False) as mock:
        login = mock.post(f"{WP}/api/auth/login").mock(
            return_value=httpx.Response(200, json={"token": "wp-jwt", "refreshToken": "wp-ref", "expiresAt": None})
        )
        mock.get(f"{WP}/api/clients").mock(return_value=httpx.Response(200, json=[{"id": 1, "name": "Acme"}]))

        async with server.mcp.session_manager.run():
            assert login.called, "lifespan should have logged in to WorkPulse at startup"
            # The model-facing side never receives the WorkPulse credentials.
            assert server.get_client()._access_token == "wp-jwt"

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8888"
            ) as c:
                # Unauthenticated -> 401, never reaches the session manager
                r = await c.post("/mcp", json=_rpc(1, "initialize"), headers=MCP_HEADERS)
                assert r.status_code == 401

                auth = {**MCP_HEADERS, "Authorization": f"Bearer {TOKEN}"}
                init = _rpc(1, "initialize", {
                    "protocolVersion": "2025-06-18", "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "0"},
                })
                r = await c.post("/mcp", json=init, headers=auth)
                assert r.status_code == 200, r.text
                sid = r.headers["mcp-session-id"]
                session = {**auth, "Mcp-Session-Id": sid, "MCP-Protocol-Version": "2025-06-18"}

                r = await c.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=session)
                assert r.status_code in (200, 202)

                r = await c.post("/mcp", json=_rpc(2, "tools/list"), headers=session)
                assert r.status_code == 200, r.text
                names = {t["name"] for t in _parse_result(r)["tools"]}
                assert names == EXPECTED_TOOLS

                r = await c.post("/mcp", json=_rpc(3, "tools/call", {"name": "list_clients", "arguments": {}}),
                                 headers=session)
                assert r.status_code == 200, r.text
                text = _parse_result(r)["content"][0]["text"]
                assert '"Acme"' in text


def _parse_result(response):
    """Streamable HTTP may answer as JSON or as an SSE stream; handle both."""
    import json

    ctype = response.headers.get("content-type", "")
    if ctype.startswith("application/json"):
        return response.json()["result"]
    for line in response.text.splitlines():
        if line.startswith("data:"):
            msg = json.loads(line[5:].strip())
            if "result" in msg:
                return msg["result"]
    raise AssertionError(f"no result in response: {response.text[:500]}")

"""WorkPulse MCP Server entry point.

Transport is selected with ``MCP_TRANSPORT``:

* ``stdio`` (default) — for Claude Desktop / Claude Code launching the server as a subprocess.
* ``streamable-http`` — network transport, protected by OAuth bearer tokens (see http_auth.py).
* ``sse`` — legacy network transport, protected the same way.

WorkPulse credentials come only from ``WORKPULSE_USERNAME`` / ``WORKPULSE_PASSWORD``
and are exchanged for a WorkPulse JWT inside the lifespan. They are never exposed
to the MCP client or the model.
"""

import logging
import os
import sys
from contextlib import asynccontextmanager

from mcp.server.mcpserver import MCPServer

from .auth import AuthManager
from .batch import BatchTracker
from .client import WorkPulseClient
from .http_auth import build_auth_from_env

# All logging to stderr — stdout is the MCP JSON-RPC transport in stdio mode
logging.basicConfig(
    stream=sys.stderr,
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

HTTP_TRANSPORTS = ("sse", "streamable-http")

# Module-level state, initialized in lifespan
_client: WorkPulseClient | None = None
_auth: AuthManager | None = None
_tracker: BatchTracker | None = None


def get_client() -> WorkPulseClient:
    assert _client is not None, "Server not initialized"
    return _client


def get_auth() -> AuthManager:
    assert _auth is not None, "Server not initialized"
    return _auth


def get_tracker() -> BatchTracker:
    assert _tracker is not None, "Server not initialized"
    return _tracker


@asynccontextmanager
async def lifespan(server: MCPServer):
    global _client, _auth, _tracker

    base_url = os.environ.get("WORKPULSE_API_URL", "http://localhost:8080")
    username = os.environ.get("WORKPULSE_USERNAME", "")
    password = os.environ.get("WORKPULSE_PASSWORD", "")

    if not username or not password:
        logger.error("WORKPULSE_USERNAME and WORKPULSE_PASSWORD must be set")
        raise RuntimeError("Missing WORKPULSE_USERNAME or WORKPULSE_PASSWORD env vars")

    data_dir = os.environ.get(
        "WORKPULSE_MCP_DATA_DIR",
        os.path.join(os.path.expanduser("~"), ".workpulse-mcp"),
    )

    _client = WorkPulseClient(base_url)
    _auth = AuthManager(_client)
    _tracker = BatchTracker(data_dir)

    try:
        await _auth.login(username, password)
        logger.info(f"WorkPulse MCP server ready (API: {base_url})")
        yield
    finally:
        await _client.close()
        _client = None
        _auth = None
        _tracker = None


_transport = os.environ.get("MCP_TRANSPORT", "stdio")
if _transport not in ("stdio", *HTTP_TRANSPORTS):
    raise RuntimeError(f"Unknown MCP_TRANSPORT {_transport!r}; use stdio, streamable-http, or sse")

_server_kwargs: dict = {
    "lifespan": lifespan,
    "instructions": (
        "Enter and query expenses, invoices, and contracts in WorkPulse. "
        "Use list_clients / list_projects to resolve IDs first. "
        "Wrap bulk inserts in start_batch so they can be undone with rollback_batch."
    ),
}

# Bearer-token protection is applied only to network transports. It is
# resolved at import time so misconfiguration fails fast, before any port opens.
_http_auth = None
if _transport in HTTP_TRANSPORTS:
    _http_auth = build_auth_from_env()
    if _http_auth.enabled:
        _server_kwargs["token_verifier"] = _http_auth.token_verifier
        _server_kwargs["auth"] = _http_auth.auth_settings

mcp = MCPServer("WorkPulse", **_server_kwargs)

# Import tools after mcp is created — they use the @mcp.tool() decorator
from .tools import expenses, invoices, contracts, lookups, batches, receipts  # noqa: E402, F401


def main():
    if _transport in HTTP_TRANSPORTS:
        host = os.environ.get("MCP_HOST", "127.0.0.1")
        port = int(os.environ.get("MCP_PORT", "8888"))
        run_kwargs: dict = {"host": host, "port": port}
        if _transport == "streamable-http":
            run_kwargs["streamable_http_path"] = os.environ.get("MCP_PATH", "/mcp")
            run_kwargs["stateless_http"] = os.environ.get("MCP_STATELESS", "").lower() in ("1", "true", "yes")
        logger.info(
            "Starting %s on %s:%s (auth=%s)",
            _transport, host, port, _http_auth.mode if _http_auth else "none",
        )
        mcp.run(transport=_transport, **run_kwargs)
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()

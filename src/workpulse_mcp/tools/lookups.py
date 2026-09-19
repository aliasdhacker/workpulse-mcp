"""Lookup tools for resolving client/project names to IDs."""

import json

from ..server import mcp, get_client, get_auth


@mcp.tool()
async def list_clients(active: bool = True) -> str:
    """List clients. Use this to find client IDs when you know a client name.

    Args:
        active: If true, only return active clients (default: true)
    """
    client = get_client()
    auth = get_auth()
    await auth.ensure_authenticated()

    params = {}
    if active:
        params["active"] = "true"

    result = await client.get("/api/clients", params=params)
    return json.dumps(result, indent=2, default=str)


@mcp.tool()
async def list_projects(client_id: int | None = None, active: bool = True) -> str:
    """List projects. Use this to find project IDs for expense tracking.

    Args:
        client_id: Filter by client ID
        active: If true, only return active projects (default: true)
    """
    client = get_client()
    auth = get_auth()
    await auth.ensure_authenticated()

    params = {}
    if client_id is not None:
        params["clientId"] = str(client_id)
    if active:
        params["active"] = "true"

    result = await client.get("/api/projects", params=params)
    return json.dumps(result, indent=2, default=str)

"""Batch management tools for tracking and rolling back inserts."""

import json

from ..server import mcp, get_client, get_auth, get_tracker


@mcp.tool()
async def start_batch(name: str) -> str:
    """Start a new named batch for tracking inserts.

    All subsequent create_expense, create_invoice, and create_contract calls
    will be automatically tagged with this batch. Use rollback_batch to undo
    all inserts in the batch.

    Args:
        name: Descriptive name for the batch (e.g. "February 2026 expenses")
    """
    tracker = get_tracker()
    batch_id = tracker.start_batch(name)
    return json.dumps({
        "batch_id": batch_id,
        "name": name,
        "message": f"Batch '{name}' started. All subsequent creates will be tracked.",
    }, indent=2)


@mcp.tool()
async def list_batches() -> str:
    """Show all batches with their tracked items and rollback status."""
    tracker = get_tracker()
    batches = tracker.list_batches()
    active = tracker.get_active_batch()

    summary = []
    for b in batches:
        summary.append({
            "id": b["id"],
            "name": b["name"],
            "created_at": b["created_at"],
            "item_count": len(b["items"]),
            "items": b["items"],
            "rolled_back": b["rolled_back"],
            "is_active": b["id"] == active,
        })

    return json.dumps(summary, indent=2, default=str)


@mcp.tool()
async def rollback_batch(batch_id: str) -> str:
    """Delete all resources created in a batch. Calls DELETE on each item in
    reverse order. This cannot be undone.

    Args:
        batch_id: The batch ID returned by start_batch
    """
    client = get_client()
    auth = get_auth()
    tracker = get_tracker()
    await auth.ensure_authenticated()

    result = await tracker.rollback_batch(batch_id, client)
    return json.dumps(result, indent=2, default=str)

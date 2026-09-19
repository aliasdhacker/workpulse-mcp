"""Contract creation and listing tools."""

import json

from ..client import APIError
from ..server import mcp, get_client, get_auth, get_tracker

VALID_TYPES = {"HOURLY", "FIXED_PRICE", "RETAINER"}
VALID_STATUSES = {"DRAFT", "SENT", "ACTIVE", "COMPLETED", "EXPIRED", "TERMINATED"}


@mcp.tool()
async def create_contract(
    client_id: int,
    title: str,
    contract_type: str = "HOURLY",
    status: str = "DRAFT",
    description: str = "",
    terms: str = "",
    scope: str = "",
    hourly_rate: float | None = None,
    estimated_hours: float | None = None,
    estimated_amount: float | None = None,
    start_date: str = "",
    end_date: str = "",
    batch_id: str | None = None,
) -> str:
    """Create a contract in WorkPulse.

    Args:
        client_id: Client ID (use list_clients to find)
        title: Contract title
        contract_type: One of: HOURLY, FIXED_PRICE, RETAINER (default: HOURLY)
        status: One of: DRAFT, SENT, ACTIVE, COMPLETED, EXPIRED, TERMINATED (default: DRAFT)
        description: Contract description
        terms: Payment terms
        scope: Scope of work
        hourly_rate: Hourly rate (for HOURLY contracts)
        estimated_hours: Estimated hours
        estimated_amount: Estimated total amount (for FIXED_PRICE contracts)
        start_date: Contract start date (YYYY-MM-DD)
        end_date: Contract end date (YYYY-MM-DD)
        batch_id: Optional batch ID for rollback tracking
    """
    contract_type = contract_type.upper()
    if contract_type not in VALID_TYPES:
        return f"Error: Invalid contract_type '{contract_type}'. Must be one of: {', '.join(sorted(VALID_TYPES))}"

    status = status.upper()
    if status not in VALID_STATUSES:
        return f"Error: Invalid status '{status}'. Must be one of: {', '.join(sorted(VALID_STATUSES))}"

    client = get_client()
    auth = get_auth()
    tracker = get_tracker()
    await auth.ensure_authenticated()

    body: dict = {
        "clientId": client_id,
        "title": title,
        "contractType": contract_type,
        "status": status,
    }
    if description:
        body["description"] = description
    if terms:
        body["terms"] = terms
    if scope:
        body["scope"] = scope
    if hourly_rate is not None:
        body["hourlyRate"] = round(hourly_rate, 2)
    if estimated_hours is not None:
        body["estimatedHours"] = round(estimated_hours, 2)
    if estimated_amount is not None:
        body["estimatedAmount"] = round(estimated_amount, 2)
    if start_date:
        body["startDate"] = start_date
    if end_date:
        body["endDate"] = end_date

    try:
        result = await client.post("/api/contracts", body=body)
        contract_id = result.get("id") if result else None
        if contract_id:
            tracker.record_item(batch_id, "contract", contract_id)
        return json.dumps(result, indent=2, default=str)
    except APIError as e:
        return f"Error creating contract: {e}"


@mcp.tool()
async def list_contracts(
    client_id: int | None = None,
    status: str | None = None,
) -> str:
    """List contracts with optional filters.

    Args:
        client_id: Filter by client ID
        status: Filter by status (DRAFT, SENT, ACTIVE, COMPLETED, EXPIRED, TERMINATED)
    """
    client = get_client()
    auth = get_auth()
    await auth.ensure_authenticated()

    params = {}
    if client_id is not None:
        params["clientId"] = str(client_id)
    if status:
        params["status"] = status.upper()

    try:
        result = await client.get("/api/contracts", params=params)
        return json.dumps(result, indent=2, default=str)
    except APIError as e:
        return f"Error listing contracts: {e}"

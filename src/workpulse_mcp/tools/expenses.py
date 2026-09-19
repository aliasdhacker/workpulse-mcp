"""Expense creation and listing tools."""

import json

from ..client import APIError
from ..server import mcp, get_client, get_auth, get_tracker

VALID_CATEGORIES = {"SUPPLIES", "SOFTWARE", "TRAVEL", "EQUIPMENT", "SUBCONTRACTOR", "OTHER"}
VALID_TAX_CATEGORIES = {"DEDUCTIBLE", "PARTIALLY_DEDUCTIBLE", "NON_DEDUCTIBLE"}


@mcp.tool()
async def create_expense(
    date: str,
    amount: float,
    category: str,
    vendor: str = "",
    description: str = "",
    receipt_reference: str = "",
    project_id: int | None = None,
    tax_category: str = "DEDUCTIBLE",
    batch_id: str | None = None,
) -> str:
    """Create a business expense in WorkPulse.

    Args:
        date: Expense date in YYYY-MM-DD format
        amount: Positive dollar amount (e.g. 45.99)
        category: One of: SUPPLIES, SOFTWARE, TRAVEL, EQUIPMENT, SUBCONTRACTOR, OTHER
        vendor: Vendor or merchant name
        description: What the expense was for
        receipt_reference: Receipt number or file reference
        project_id: Optional project ID to associate the expense with
        tax_category: One of: DEDUCTIBLE, PARTIALLY_DEDUCTIBLE, NON_DEDUCTIBLE (default: DEDUCTIBLE)
        batch_id: Optional batch ID to track this insert for rollback
    """
    category = category.upper()
    if category not in VALID_CATEGORIES:
        return f"Error: Invalid category '{category}'. Must be one of: {', '.join(sorted(VALID_CATEGORIES))}"

    tax_category = tax_category.upper()
    if tax_category not in VALID_TAX_CATEGORIES:
        return f"Error: Invalid tax_category '{tax_category}'. Must be one of: {', '.join(sorted(VALID_TAX_CATEGORIES))}"

    if amount <= 0:
        return "Error: Amount must be positive"

    client = get_client()
    auth = get_auth()
    tracker = get_tracker()
    await auth.ensure_authenticated()

    body: dict = {
        "date": date,
        "amount": round(amount, 2),
        "category": category,
        "taxCategory": tax_category,
    }
    if vendor:
        body["vendor"] = vendor
    if description:
        body["description"] = description
    if receipt_reference:
        body["receiptReference"] = receipt_reference
    if project_id is not None:
        body["projectId"] = project_id

    try:
        result = await client.post("/api/expenses", body=body)
        expense_id = result.get("id") if result else None
        if expense_id:
            tracker.record_item(batch_id, "expense", expense_id)
        return json.dumps(result, indent=2, default=str)
    except APIError as e:
        return f"Error creating expense: {e}"


@mcp.tool()
async def list_expenses(
    start: str | None = None,
    end: str | None = None,
    category: str | None = None,
) -> str:
    """List expenses with optional filters.

    Args:
        start: Filter start date (YYYY-MM-DD)
        end: Filter end date (YYYY-MM-DD)
        category: Filter by category (SUPPLIES, SOFTWARE, TRAVEL, EQUIPMENT, SUBCONTRACTOR, OTHER)
    """
    client = get_client()
    auth = get_auth()
    await auth.ensure_authenticated()

    params = {}
    if start:
        params["start"] = start
    if end:
        params["end"] = end
    if category:
        params["category"] = category.upper()

    try:
        result = await client.get("/api/expenses", params=params)
        return json.dumps(result, indent=2, default=str)
    except APIError as e:
        return f"Error listing expenses: {e}"

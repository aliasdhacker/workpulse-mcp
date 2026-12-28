"""Invoice creation, generation, and listing tools."""

import json

from ..client import APIError
from ..server import mcp, get_client, get_auth, get_tracker

VALID_STATUSES = {"DRAFT", "SENT", "PAID"}


@mcp.tool()
async def create_invoice(
    client_id: int,
    invoice_number: str,
    invoice_date: str,
    subtotal: float = 0.0,
    total: float | None = None,
    status: str = "DRAFT",
    period_start: str = "",
    period_end: str = "",
    adjustment: float | None = None,
    adjustment_note: str = "",
    discount_amount: float | None = None,
    discount_percent: float | None = None,
    discount_reason: str = "",
    due_date: str = "",
    notes: str = "",
    batch_id: str | None = None,
) -> str:
    """Create an invoice directly in WorkPulse.

    Args:
        client_id: Client ID (use list_clients to find)
        invoice_number: Invoice number string (e.g. "INV-2026-001")
        invoice_date: Invoice date in YYYY-MM-DD format
        subtotal: Subtotal amount before adjustments
        total: Total amount after adjustments/discounts. Defaults to subtotal;
            required when an adjustment or discount is given
        status: One of: DRAFT, SENT, PAID (default: DRAFT)
        period_start: Billing period start date (YYYY-MM-DD)
        period_end: Billing period end date (YYYY-MM-DD)
        adjustment: Adjustment amount (can be negative)
        adjustment_note: Reason for adjustment
        discount_amount: Fixed discount amount
        discount_percent: Percentage discount (0-100)
        discount_reason: Reason for discount
        due_date: Payment due date (YYYY-MM-DD)
        notes: Additional notes
        batch_id: Optional batch ID for rollback tracking
    """
    status = status.upper()
    if status not in VALID_STATUSES:
        return f"Error: Invalid status '{status}'. Must be one of: {', '.join(sorted(VALID_STATUSES))}"

    if total is None:
        if adjustment or discount_amount or discount_percent:
            return "Error: Give total (the amount after the adjustment or discount)"
        total = subtotal

    client = get_client()
    auth = get_auth()
    tracker = get_tracker()
    await auth.ensure_authenticated()

    body: dict = {
        "clientId": client_id,
        "invoiceNumber": invoice_number,
        "invoiceDate": invoice_date,
        "subtotal": round(subtotal, 2),
        "total": round(total, 2),
        "status": status,
    }
    if period_start:
        body["periodStart"] = period_start
    if period_end:
        body["periodEnd"] = period_end
    if adjustment is not None:
        body["adjustment"] = round(adjustment, 2)
    if adjustment_note:
        body["adjustmentNote"] = adjustment_note
    if discount_amount is not None:
        body["discountAmount"] = round(discount_amount, 2)
    if discount_percent is not None:
        body["discountPercent"] = round(discount_percent, 2)
    if discount_reason:
        body["discountReason"] = discount_reason
    if due_date:
        body["dueDate"] = due_date
    if notes:
        body["notes"] = notes

    try:
        result = await client.post("/api/invoices", body=body)
        invoice_id = result.get("id") if result else None
        if invoice_id:
            tracker.record_item(batch_id, "invoice", invoice_id)
        return json.dumps(result, indent=2, default=str)
    except APIError as e:
        return f"Error creating invoice: {e}"


@mcp.tool()
async def generate_invoice(
    client_id: int,
    period_start: str,
    period_end: str,
    invoice_number: str = "",
    invoice_date: str = "",
    adjustment: float | None = None,
    adjustment_note: str = "",
    notes: str = "",
    batch_id: str | None = None,
) -> str:
    """Generate an invoice from billable time entries for a client and date range.

    This automatically pulls billable time entries and creates line items.

    Args:
        client_id: Client ID (use list_clients to find)
        period_start: Start of billing period (YYYY-MM-DD)
        period_end: End of billing period (YYYY-MM-DD)
        invoice_number: Optional invoice number override
        invoice_date: Optional invoice date override (YYYY-MM-DD)
        adjustment: Optional adjustment amount
        adjustment_note: Reason for adjustment
        notes: Additional notes
        batch_id: Optional batch ID for rollback tracking
    """
    client = get_client()
    auth = get_auth()
    tracker = get_tracker()
    await auth.ensure_authenticated()

    body: dict = {
        "clientId": client_id,
        "periodStart": period_start,
        "periodEnd": period_end,
    }
    if invoice_number:
        body["invoiceNumber"] = invoice_number
    if invoice_date:
        body["invoiceDate"] = invoice_date
    if adjustment is not None:
        body["adjustment"] = round(adjustment, 2)
    if adjustment_note:
        body["adjustmentNote"] = adjustment_note
    if notes:
        body["notes"] = notes

    try:
        result = await client.post("/api/invoices/generate", body=body)
        invoice_id = result.get("id") if result else None
        if invoice_id:
            tracker.record_item(batch_id, "invoice", invoice_id)
        return json.dumps(result, indent=2, default=str)
    except APIError as e:
        return f"Error generating invoice: {e}"


@mcp.tool()
async def list_invoices(
    client_id: int | None = None,
    status: str | None = None,
) -> str:
    """List invoices with optional filters.

    Args:
        client_id: Filter by client ID
        status: Filter by status (DRAFT, SENT, PAID)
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
        result = await client.get("/api/invoices", params=params)
        return json.dumps(result, indent=2, default=str)
    except APIError as e:
        return f"Error listing invoices: {e}"

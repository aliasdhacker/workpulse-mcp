"""Client for the DriftMoney OCR Pipeline API.

The pipeline (DocTR + Ollama) extracts structured financial data from
PDFs and images. This client calls the pipeline and maps the DriftMoney
DSL output to WorkPulse expense format.

Pipeline endpoint: POST /parse  (multipart file upload)
Returns DriftMoney DSL: Transaction[], Bill[], Debt[]
"""

import logging
import os

import httpx

logger = logging.getLogger(__name__)

# Map DriftMoney categories → WorkPulse ExpenseCategory
CATEGORY_MAP = {
    # Common DriftMoney categories from bank statement parsing
    "food": "SUPPLIES",
    "groceries": "SUPPLIES",
    "dining": "SUPPLIES",
    "restaurant": "SUPPLIES",
    "shopping": "SUPPLIES",
    "retail": "SUPPLIES",
    "supplies": "SUPPLIES",
    "office": "SUPPLIES",
    "software": "SOFTWARE",
    "subscription": "SOFTWARE",
    "saas": "SOFTWARE",
    "digital": "SOFTWARE",
    "travel": "TRAVEL",
    "transportation": "TRAVEL",
    "gas": "TRAVEL",
    "fuel": "TRAVEL",
    "uber": "TRAVEL",
    "lyft": "TRAVEL",
    "airline": "TRAVEL",
    "hotel": "TRAVEL",
    "equipment": "EQUIPMENT",
    "hardware": "EQUIPMENT",
    "electronics": "EQUIPMENT",
    "contractor": "SUBCONTRACTOR",
    "subcontractor": "SUBCONTRACTOR",
    "freelance": "SUBCONTRACTOR",
    "utilities": "OTHER",
    "insurance": "OTHER",
    "medical": "OTHER",
    "health": "OTHER",
    "entertainment": "OTHER",
    "transfer": "OTHER",
    "payment": "OTHER",
    "fee": "OTHER",
    "other": "OTHER",
}

VALID_CATEGORIES = {"SUPPLIES", "SOFTWARE", "TRAVEL", "EQUIPMENT", "SUBCONTRACTOR", "OTHER"}


def map_category(driftmoney_category: str | None) -> str:
    """Map a DriftMoney category string to a WorkPulse ExpenseCategory."""
    if not driftmoney_category:
        return "OTHER"
    key = driftmoney_category.strip().lower()
    return CATEGORY_MAP.get(key, "OTHER")


class OCRPipelineClient:
    """Client for the DriftMoney OCR Pipeline API (DocTR + Ollama)."""

    def __init__(self, base_url: str | None = None):
        self.base_url = (
            base_url or os.environ.get("OCR_PIPELINE_URL", "http://localhost:8000")
        ).rstrip("/")
        # OCR can be slow on large documents
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(300.0))

    async def close(self):
        await self._client.aclose()

    async def health(self) -> bool:
        """Check if the pipeline API is reachable."""
        try:
            response = await self._client.get(f"{self.base_url}/health")
            return response.status_code == 200
        except (httpx.NetworkError, httpx.TimeoutException):
            return False

    async def parse_file(self, file_path: str) -> dict:
        """Send a file to the pipeline for OCR + LLM extraction.

        Returns the raw DriftMoney DSL response.
        """
        filename = os.path.basename(file_path)
        with open(file_path, "rb") as f:
            response = await self._client.post(
                f"{self.base_url}/parse",
                files={"file": (filename, f)},
            )
        response.raise_for_status()
        return response.json()

    def to_expenses(self, pipeline_response: dict) -> list[dict]:
        """Map DriftMoney DSL response to WorkPulse expense dicts.

        Handles:
        - transactions[] → expenses (filtering out income/credits)
        - bill → single expense
        - debts are informational only (returned separately)

        Returns list of dicts ready for WorkPulse POST /api/expenses.
        """
        expenses = []

        # Handle transactions (from bank/credit card statements)
        transactions = pipeline_response.get("transactions", [])
        for txn in transactions:
            txn_type = (txn.get("type") or "").lower()

            # Skip income and credits — only process expenses and bill payments
            if txn_type in ("income", "credit"):
                continue

            amount = txn.get("amount")
            if amount is None:
                continue
            try:
                amount = abs(float(amount))
            except (ValueError, TypeError):
                continue
            if amount <= 0:
                continue

            expense = {
                "date": txn.get("date", ""),
                "amount": round(amount, 2),
                "category": map_category(txn.get("category")),
                "vendor": txn.get("description", ""),
                "description": txn.get("description", ""),
            }
            expenses.append(expense)

        # Handle bill (from utility bill documents)
        bill = pipeline_response.get("bill")
        if bill:
            amount = bill.get("amount")
            if amount is not None:
                try:
                    amount = abs(float(amount))
                except (ValueError, TypeError):
                    amount = None

            if amount and amount > 0:
                # Reconstruct date from billMonth + dueDay
                bill_month = bill.get("billMonth", "")  # "YYYY-MM"
                due_day = bill.get("dueDay") or 1  # the key may be present but null
                date = f"{bill_month}-{int(due_day):02d}" if bill_month else ""

                expense = {
                    "date": date,
                    "amount": round(amount, 2),
                    "category": "OTHER",
                    "vendor": bill.get("name", ""),
                    "description": f"Bill: {bill.get('name', '')}",
                }
                expenses.append(expense)

        return expenses

    def extract_debts(self, pipeline_response: dict) -> list[dict]:
        """Extract debt info from pipeline response (informational only)."""
        debts = []

        # Single debt object (loan statement)
        debt = pipeline_response.get("debt")
        if debt:
            debts.append(debt)

        # Debt from credit card statement
        if "balance" in pipeline_response and "company" in pipeline_response:
            debts.append({
                "company": pipeline_response.get("company"),
                "balance": pipeline_response.get("balance"),
                "minimumPayment": pipeline_response.get("minimumPayment"),
                "paymentDueDay": pipeline_response.get("paymentDueDay"),
            })

        return debts

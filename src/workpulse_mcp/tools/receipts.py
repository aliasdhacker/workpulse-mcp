"""Receipt and document processing tools via the DriftMoney OCR Pipeline.

Uses the existing DocTR + Ollama pipeline (POST /parse) to extract
financial data, then maps DriftMoney DSL to WorkPulse expenses.
"""

import json
import os

from ..client import APIError
from ..server import mcp, get_client, get_auth, get_tracker
from ..ocr_pipeline import OCRPipelineClient
from .expenses import VALID_TAX_CATEGORIES

SUPPORTED_EXTENSIONS = {
    ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tiff", ".tif", ".webp",
}


def _tax_category_error(value: str) -> str:
    return (
        f"Error: Invalid default_tax_category '{value}'. "
        f"Must be one of: {', '.join(sorted(VALID_TAX_CATEGORIES))}"
    )


@mcp.tool()
async def process_document(
    file_path: str,
    batch_id: str | None = None,
    default_tax_category: str = "DEDUCTIBLE",
    dry_run: bool = False,
) -> str:
    """Extract expenses from a financial document using the OCR pipeline.

    Sends the file to the DriftMoney OCR pipeline (DocTR + Ollama) which
    extracts transactions, bills, and debts. Transactions and bills are
    mapped to WorkPulse expenses. Debts are returned as informational data.

    Supported: PDF, PNG, JPG, TIFF, BMP, WEBP, GIF

    Set OCR_PIPELINE_URL env var to configure (default: http://localhost:8000).

    Args:
        file_path: Path to the document (PDF, image, etc.)
        batch_id: Optional batch ID for rollback tracking
        default_tax_category: Tax category for created expenses (DEDUCTIBLE, PARTIALLY_DEDUCTIBLE, NON_DEDUCTIBLE)
        dry_run: If true, extract and show data without creating expenses
    """
    default_tax_category = default_tax_category.upper()
    if default_tax_category not in VALID_TAX_CATEGORIES:
        return _tax_category_error(default_tax_category)

    if not os.path.exists(file_path):
        return f"Error: File not found: {file_path}"

    ext = os.path.splitext(file_path)[1].lower()
    if ext not in SUPPORTED_EXTENSIONS:
        return f"Error: Unsupported file type '{ext}'. Supported: {', '.join(sorted(SUPPORTED_EXTENSIONS))}"

    pipeline = OCRPipelineClient()

    try:
        raw_response = await pipeline.parse_file(file_path)
    except Exception as e:
        return f"Error calling OCR pipeline: {e}"
    finally:
        await pipeline.close()

    # Map to WorkPulse expenses
    try:
        expenses = pipeline.to_expenses(raw_response)
        debts = pipeline.extract_debts(raw_response)
    except (ValueError, TypeError, AttributeError, OverflowError) as e:
        return (
            f"Error: Could not read the OCR pipeline output for {file_path}. "
            f"No expenses were created. Details: {e}"
        )

    if not expenses and not debts:
        return json.dumps({
            "file": file_path,
            "message": "No financial data could be extracted",
            "raw_response": raw_response,
        }, indent=2, default=str)

    if dry_run:
        return json.dumps({
            "mode": "dry_run",
            "file": file_path,
            "expense_count": len(expenses),
            "expenses": expenses,
            "debts": debts,
            "raw_response": raw_response,
        }, indent=2, default=str)

    # Create expenses in WorkPulse
    client = get_client()
    auth = get_auth()
    tracker = get_tracker()
    await auth.ensure_authenticated()

    created = []
    errors = []

    for i, item in enumerate(expenses):
        if not item.get("date") or not item.get("amount"):
            errors.append(f"Item {i + 1}: missing date or amount — {item}")
            continue

        body = {
            "date": item["date"],
            "amount": item["amount"],
            "category": item.get("category", "OTHER"),
            "taxCategory": default_tax_category,
        }
        if item.get("vendor"):
            body["vendor"] = item["vendor"]
        if item.get("description"):
            body["description"] = item["description"]

        try:
            result = await client.post("/api/expenses", body=body)
            expense_id = result.get("id") if result else None
            if expense_id:
                tracker.record_item(batch_id, "expense", expense_id)
            created.append(result)
        except APIError as e:
            errors.append(f"Item {i + 1}: API error — {e}")

    output = {
        "file": file_path,
        "extracted_count": len(expenses),
        "created_count": len(created),
        "error_count": len(errors),
        "created": created,
        "errors": errors,
    }
    if debts:
        output["debts_found"] = debts
    return json.dumps(output, indent=2, default=str)


@mcp.tool()
async def process_documents_folder(
    folder_path: str,
    batch_name: str = "",
    default_tax_category: str = "DEDUCTIBLE",
    dry_run: bool = False,
) -> str:
    """Process all financial documents in a folder through the OCR pipeline.

    Automatically starts a batch for rollback tracking. Processes all
    supported files (PDFs, images) in the folder.

    Args:
        folder_path: Path to folder containing documents
        batch_name: Name for the batch (defaults to folder name)
        default_tax_category: Tax category for created expenses (default: DEDUCTIBLE)
        dry_run: If true, extract and show data without creating expenses
    """
    default_tax_category = default_tax_category.upper()
    if default_tax_category not in VALID_TAX_CATEGORIES:
        return _tax_category_error(default_tax_category)

    if not os.path.isdir(folder_path):
        return f"Error: Directory not found: {folder_path}"

    files = sorted(
        f for f in os.listdir(folder_path)
        if os.path.splitext(f)[1].lower() in SUPPORTED_EXTENSIONS
    )

    if not files:
        return f"No supported files found in {folder_path}. Supported: {', '.join(sorted(SUPPORTED_EXTENSIONS))}"

    # Start a batch unless dry run
    tracker = get_tracker()
    batch_id = None
    if not dry_run:
        name = batch_name or os.path.basename(folder_path.rstrip("/\\"))
        # Items are recorded by ID below. Staying inactive keeps later manual
        # entries out of this batch, so rolling it back can't delete them.
        batch_id = tracker.start_batch(name, activate=False)

    pipeline = OCRPipelineClient()
    client = get_client()
    auth = get_auth()
    if not dry_run:
        await auth.ensure_authenticated()

    all_results = []
    total_created = 0
    total_errors = 0
    all_debts = []

    for filename in files:
        file_path = os.path.join(folder_path, filename)

        try:
            raw_response = await pipeline.parse_file(file_path)
        except Exception as e:
            all_results.append({"file": filename, "status": "error", "reason": str(e)})
            total_errors += 1
            continue

        try:
            expenses = pipeline.to_expenses(raw_response)
            debts = pipeline.extract_debts(raw_response)
        except (ValueError, TypeError, AttributeError, OverflowError) as e:
            # One odd value from the OCR model must not end the whole import
            reason = f"unreadable pipeline output: {e}"
            all_results.append({"file": filename, "status": "error", "reason": reason})
            total_errors += 1
            continue
        if debts:
            all_debts.extend(debts)

        if not expenses:
            all_results.append({"file": filename, "status": "no_expenses", "debts": debts or None})
            continue

        if dry_run:
            all_results.append({"file": filename, "expenses": expenses, "debts": debts or None})
            continue

        # Create expenses
        file_created = 0
        file_errors = []
        for item in expenses:
            if not item.get("date") or not item.get("amount"):
                file_errors.append(f"missing date/amount: {item}")
                continue

            body = {
                "date": item["date"],
                "amount": item["amount"],
                "category": item.get("category", "OTHER"),
                "taxCategory": default_tax_category,
            }
            if item.get("vendor"):
                body["vendor"] = item["vendor"]
            if item.get("description"):
                body["description"] = item["description"]

            try:
                result = await client.post("/api/expenses", body=body)
                expense_id = result.get("id") if result else None
                if expense_id:
                    tracker.record_item(batch_id, "expense", expense_id)
                file_created += 1
            except APIError as e:
                file_errors.append(str(e))

        total_created += file_created
        total_errors += len(file_errors)
        all_results.append({
            "file": filename,
            "extracted": len(expenses),
            "created": file_created,
            "errors": file_errors if file_errors else None,
        })

    await pipeline.close()

    summary = {
        "folder": folder_path,
        "files_processed": len(files),
        "total_created": total_created,
        "total_errors": total_errors,
        "results": all_results,
    }
    if batch_id:
        summary["batch_id"] = batch_id
        summary["batch_name"] = batch_name or os.path.basename(folder_path.rstrip("/\\"))
    if all_debts:
        summary["debts_found"] = all_debts

    return json.dumps(summary, indent=2, default=str)

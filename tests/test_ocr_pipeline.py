"""DriftMoney → WorkPulse mapping tests (no live pipeline calls)."""

import pytest

from workpulse_mcp.ocr_pipeline import OCRPipelineClient


@pytest.mark.parametrize(
    ("due_day", "expected"),
    [(None, "2026-03-01"), ("", "2026-03-01"), (7, "2026-03-07"), ("15", "2026-03-15")],
)
async def test_bill_due_day(due_day, expected):
    pipeline = OCRPipelineClient("http://pipeline.test")
    bill = {"name": "Power Co", "amount": 80, "billMonth": "2026-03", "dueDay": due_day}

    expenses = pipeline.to_expenses({"bill": bill})
    await pipeline.close()

    assert [e["date"] for e in expenses] == [expected]

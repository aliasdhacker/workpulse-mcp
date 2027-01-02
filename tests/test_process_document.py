"""Single-document import with odd OCR pipeline output (no live calls)."""

import pytest

from workpulse_mcp.ocr_pipeline import OCRPipelineClient
from workpulse_mcp.tools import receipts


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("reply", [
    {"bill": {"name": "Power Co", "amount": 80, "billMonth": "2026-03", "dueDay": "15th"}},
    {"bill": {"name": "Power Co", "amount": 80, "billMonth": "2026-03", "dueDay": [15]}},
    [{"date": "2026-03-15", "amount": 80}],
])
async def test_odd_pipeline_output_gets_a_clear_message(monkeypatch, tmp_path, reply, dry_run):
    async def parse_file(self, file_path):
        return reply

    def no_workpulse():
        raise AssertionError("WorkPulse must not be contacted")

    monkeypatch.setattr(OCRPipelineClient, "parse_file", parse_file)
    monkeypatch.setattr(receipts, "get_client", no_workpulse)
    path = tmp_path / "bill.pdf"
    path.write_bytes(b"x")

    result = await receipts.process_document(str(path), dry_run=dry_run)

    assert result.startswith(f"Error: Could not read the OCR pipeline output for {path}")
    assert "No expenses were created." in result

"""Folder import batch tests (no live WorkPulse or OCR calls)."""

import json

from workpulse_mcp.batch import BatchTracker


class FakeAuth:
    async def ensure_authenticated(self):
        pass


class FakeClient:
    def __init__(self):
        self.next_id = 0

    async def post(self, endpoint, body=None):
        self.next_id += 1
        return {"id": self.next_id}


class FakePipeline:
    async def parse_file(self, file_path):
        return {}

    def to_expenses(self, response):
        return [{"date": "2026-01-15", "amount": 10.0}]

    def extract_debts(self, response):
        return []

    async def close(self):
        pass


async def test_folder_import_batch_does_not_collect_later_entries(tmp_path, monkeypatch):
    monkeypatch.delenv("MCP_TRANSPORT", raising=False)
    from workpulse_mcp import server
    from workpulse_mcp.tools import expenses, receipts

    tracker = BatchTracker(str(tmp_path / "state"))
    monkeypatch.setattr(server, "_tracker", tracker)
    monkeypatch.setattr(server, "_client", FakeClient())
    monkeypatch.setattr(server, "_auth", FakeAuth())
    monkeypatch.setattr(receipts, "OCRPipelineClient", FakePipeline)

    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "receipt.pdf").write_bytes(b"x")

    manual_batch = tracker.start_batch("manual")
    summary = json.loads(await receipts.process_documents_folder(str(folder)))
    await expenses.create_expense(date="2026-01-16", amount=5.0, category="OTHER")

    items = {b["id"]: [i["id"] for i in b["items"]] for b in tracker.list_batches()}
    assert items[summary["batch_id"]] == [1]
    assert items[manual_batch] == [2]
    assert tracker.get_active_batch() == manual_batch

"""Folder import tests (pipeline and WorkPulse mocked; no live calls)."""

import json

from workpulse_mcp.batch import BatchTracker
from workpulse_mcp.ocr_pipeline import OCRPipelineClient
from workpulse_mcp.tools import receipts


class FakeAuth:
    async def ensure_authenticated(self):
        pass


class FakeWorkPulse:
    def __init__(self):
        self.posted = []

    async def post(self, endpoint, body=None):
        self.posted.append(body)
        return {"id": len(self.posted)}


def _receipt(description):
    return {"transactions": [{"date": "2026-12-01", "amount": 5, "description": description}]}


async def test_one_unreadable_file_does_not_stop_the_folder(monkeypatch, tmp_path):
    pages = {
        "a.pdf": _receipt("first"),
        "b.pdf": {"bill": {"name": "Power", "amount": 40, "billMonth": "2026-12", "dueDay": "15th"}},
        "c.pdf": _receipt("last"),
    }
    folder = tmp_path / "docs"
    folder.mkdir()
    for name in pages:
        (folder / name).write_bytes(b"x")

    async def parse_file(self, file_path):
        return pages[file_path[-5:]]

    client = FakeWorkPulse()
    tracker = BatchTracker(str(tmp_path / "data"))
    monkeypatch.setattr(OCRPipelineClient, "parse_file", parse_file)
    monkeypatch.setattr(receipts, "get_client", lambda: client)
    monkeypatch.setattr(receipts, "get_auth", FakeAuth)
    monkeypatch.setattr(receipts, "get_tracker", lambda: tracker)

    summary = json.loads(await receipts.process_documents_folder(str(folder)))

    assert [body["vendor"] for body in client.posted] == ["first", "last"]
    assert (summary["total_created"], summary["total_errors"]) == (2, 1)
    failed = summary["results"][1]
    assert (failed["file"], failed["status"]) == ("b.pdf", "error")
    assert "15th" in failed["reason"]
    assert summary["batch_id"]

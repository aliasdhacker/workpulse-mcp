"""default_tax_category checks for the OCR tools (no live WorkPulse or OCR calls)."""

import pytest


class FakeAuth:
    async def ensure_authenticated(self):
        pass


class FakeClient:
    def __init__(self):
        self.bodies = []

    async def post(self, endpoint, body=None):
        self.bodies.append(body)
        return {"id": len(self.bodies)}


class FakePipeline:
    async def parse_file(self, file_path):
        return {}

    def to_expenses(self, response):
        return [{"date": "2026-01-15", "amount": 10.0}]

    def extract_debts(self, response):
        return []

    async def close(self):
        pass


@pytest.fixture
def tools(tmp_path, monkeypatch):
    monkeypatch.delenv("MCP_TRANSPORT", raising=False)
    from workpulse_mcp import server
    from workpulse_mcp.batch import BatchTracker
    from workpulse_mcp.tools import receipts

    client = FakeClient()
    tracker = BatchTracker(str(tmp_path / "state"))
    monkeypatch.setattr(server, "_tracker", tracker)
    monkeypatch.setattr(server, "_client", client)
    monkeypatch.setattr(server, "_auth", FakeAuth())
    monkeypatch.setattr(receipts, "OCRPipelineClient", FakePipeline)

    folder = tmp_path / "docs"
    folder.mkdir()
    document = folder / "receipt.pdf"
    document.write_bytes(b"x")

    calls = {
        "process_document": (receipts.process_document, str(document)),
        "process_documents_folder": (receipts.process_documents_folder, str(folder)),
    }
    return calls, client, tracker


@pytest.mark.parametrize("name", ["process_document", "process_documents_folder"])
async def test_lower_case_tax_category_is_upper_cased(tools, name):
    calls, client, _ = tools
    func, path = calls[name]

    await func(path, default_tax_category="non_deductible")

    assert [b["taxCategory"] for b in client.bodies] == ["NON_DEDUCTIBLE"]


@pytest.mark.parametrize("name", ["process_document", "process_documents_folder"])
async def test_unknown_tax_category_creates_nothing(tools, name):
    calls, client, tracker = tools
    func, path = calls[name]

    result = await func(path, default_tax_category="PERSONAL")

    assert result.startswith("Error: Invalid default_tax_category 'PERSONAL'")
    assert client.bodies == []
    assert tracker.list_batches() == []

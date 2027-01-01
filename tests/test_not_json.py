"""A reply that is not JSON, such as an HTML page with status 200 (no live calls)."""

import json

import httpx
import pytest
import respx

from workpulse_mcp.batch import BatchTracker
from workpulse_mcp.client import APIError, WorkPulseClient
from workpulse_mcp.ocr_pipeline import OCRPipelineClient
from workpulse_mcp.tools import receipts

BASE = "http://workpulse.test"
PAGE = httpx.Response(200, html="<html><body>Down for maintenance</body></html>")


@pytest.fixture
async def client():
    c = WorkPulseClient(BASE)
    yield c
    await c.close()


@pytest.mark.parametrize("method", ["get", "post", "put", "delete"])
async def test_a_page_instead_of_json_is_an_api_error(client, method):
    with respx.mock as mock:
        mock.route(method=method.upper(), url=f"{BASE}/api/expenses/1").mock(return_value=PAGE)
        with pytest.raises(APIError, match="not JSON") as caught:
            await getattr(client, method)("/api/expenses/1")
    assert caught.value.status_code == 200
    assert "<html>" not in str(caught.value)
    # Only a create can leave a duplicate behind if the user simply tries again
    assert ("may have been saved" in str(caught.value)) == (method == "post")


async def test_folder_import_carries_on_after_a_page(client, monkeypatch, tmp_path):
    class FakeAuth:
        async def ensure_authenticated(self):
            pass

    async def parse_file(self, file_path):
        return {"transactions": [{"date": "2026-12-01", "amount": 5, "description": "x"}]}

    folder = tmp_path / "docs"
    folder.mkdir()
    for name in ("a.pdf", "b.pdf", "c.pdf"):
        (folder / name).write_bytes(b"x")

    tracker = BatchTracker(str(tmp_path / "data"))
    monkeypatch.setattr(OCRPipelineClient, "parse_file", parse_file)
    monkeypatch.setattr(receipts, "get_client", lambda: client)
    monkeypatch.setattr(receipts, "get_auth", FakeAuth)
    monkeypatch.setattr(receipts, "get_tracker", lambda: tracker)

    with respx.mock as mock:
        mock.post(f"{BASE}/api/expenses").mock(
            side_effect=[httpx.Response(201, json={"id": 1}), PAGE, httpx.Response(201, json={"id": 3})]
        )
        summary = json.loads(await receipts.process_documents_folder(str(folder)))

    assert (summary["total_created"], summary["total_errors"]) == (2, 1)
    assert "may have been saved" in summary["results"][1]["errors"][0]
    assert summary["batch_id"]

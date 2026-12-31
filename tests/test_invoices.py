"""create_invoice tool tests (WorkPulse faked)."""

import importlib

import pytest


class FakeClient:
    def __init__(self):
        self.bodies = []

    async def post(self, endpoint, body=None):
        self.bodies.append(body)
        return {"id": 1, **body}


class FakeAuth:
    async def ensure_authenticated(self):
        pass


class FakeTracker:
    def record_item(self, *args):
        pass


@pytest.fixture
def create_invoice(monkeypatch):
    importlib.import_module("workpulse_mcp.server")
    invoices = importlib.import_module("workpulse_mcp.tools.invoices")
    client = FakeClient()
    monkeypatch.setattr(invoices, "get_client", lambda: client)
    monkeypatch.setattr(invoices, "get_auth", FakeAuth)
    monkeypatch.setattr(invoices, "get_tracker", FakeTracker)

    async def call(**kwargs):
        result = await invoices.create_invoice(
            client_id=1, invoice_number="INV-1", invoice_date="2026-03-01", **kwargs
        )
        return result, client.bodies

    return call


@pytest.mark.parametrize(
    ("amounts", "expected_total"),
    [
        ({"subtotal": 3200.0}, 3200.0),
        ({"subtotal": 3200.0, "adjustment": 0.0, "discount_percent": 0.0}, 3200.0),
        ({"subtotal": 3200.0, "total": 3000.0, "discount_amount": 200.0}, 3000.0),
        ({"subtotal": 3200.0, "total": 0.0, "discount_percent": 100.0}, 0.0),
    ],
)
async def test_total_sent_to_workpulse(create_invoice, amounts, expected_total):
    _, bodies = await create_invoice(**amounts)

    assert [b["total"] for b in bodies] == [expected_total]


@pytest.mark.parametrize("change", ["adjustment", "discount_amount", "discount_percent"])
async def test_omitted_total_with_a_change_creates_nothing(create_invoice, change):
    result, bodies = await create_invoice(subtotal=3200.0, **{change: 10.0})

    assert result.startswith("Error:") and "total" in result
    assert bodies == []

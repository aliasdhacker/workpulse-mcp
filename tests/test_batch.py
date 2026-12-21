"""Batch rollback tests (no live WorkPulse calls)."""

from workpulse_mcp.batch import BatchTracker
from workpulse_mcp.client import APIError


class FakeClient:
    def __init__(self, failures=None):
        self.failures = failures or {}
        self.calls = []

    async def delete(self, endpoint):
        self.calls.append(endpoint)
        if endpoint in self.failures:
            raise APIError("boom", status_code=self.failures[endpoint])


def _batch(tmp_path):
    tracker = BatchTracker(str(tmp_path))
    batch_id = tracker.start_batch("test")
    tracker.record_item(batch_id, "expense", 1)
    tracker.record_item(batch_id, "invoice", 2)
    return tracker, batch_id


async def test_partial_rollback_can_be_retried(tmp_path):
    tracker, batch_id = _batch(tmp_path)

    first = await tracker.rollback_batch(batch_id, FakeClient({"/api/expenses/1": 500}))
    assert (first["succeeded"], first["failed"], first["rolled_back"]) == (1, 1, False)

    # Survives a restart; only the item that failed is deleted again.
    client = FakeClient()
    second = await BatchTracker(str(tmp_path)).rollback_batch(batch_id, client)
    assert client.calls == ["/api/expenses/1"]
    assert (second["succeeded"], second["failed"], second["rolled_back"]) == (1, 0, True)


async def test_already_deleted_item_counts_as_rolled_back(tmp_path):
    tracker, batch_id = _batch(tmp_path)

    result = await tracker.rollback_batch(batch_id, FakeClient({"/api/invoices/2": 404}))
    assert (result["succeeded"], result["failed"], result["rolled_back"]) == (2, 0, True)

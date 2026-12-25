"""Batch rollback tests (no live WorkPulse calls)."""

import pytest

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


@pytest.mark.parametrize("failures", [{}, {"/api/expenses/1": 500}], ids=["full", "partial"])
async def test_rollback_stops_collecting_into_the_batch(tmp_path, failures):
    tracker, batch_id = _batch(tmp_path)

    await tracker.rollback_batch(batch_id, FakeClient(failures))
    tracker.record_item(None, "expense", 3)

    reloaded = BatchTracker(str(tmp_path))
    assert reloaded.get_active_batch() is None
    assert [i["id"] for i in reloaded.list_batches()[0]["items"]] == [1, 2]


async def test_rolled_back_batch_saved_as_active_is_ignored(tmp_path):
    tracker, _ = _batch(tmp_path)
    # State written by versions that left a rolled-back batch active.
    tracker.list_batches()[0]["rolled_back"] = True
    tracker.record_item(None, "expense", 3)

    assert tracker.get_active_batch() is None
    assert len(tracker.list_batches()[0]["items"]) == 2


async def test_rolling_back_an_older_batch_keeps_the_active_one(tmp_path):
    tracker, old_id = _batch(tmp_path)
    new_id = tracker.start_batch("newer")

    await tracker.rollback_batch(old_id, FakeClient())

    assert tracker.get_active_batch() == new_id

"""Batch tracking for rollback of bulk inserts."""

import json
import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any

from .client import WorkPulseClient, APIError

logger = logging.getLogger(__name__)

ENTITY_ENDPOINTS = {
    "expense": "/api/expenses",
    "invoice": "/api/invoices",
    "contract": "/api/contracts",
}


class BatchTracker:
    """Tracks created resources by batch for rollback capability.

    Persists batch data to a JSON file so batches survive server restarts.
    """

    def __init__(self, data_dir: str):
        self._data_dir = data_dir
        self._file_path = os.path.join(data_dir, "batches.json")
        self._data: dict[str, Any] = {"batches": {}, "active_batch": None}
        self._load()

    def _load(self):
        if os.path.exists(self._file_path):
            try:
                with open(self._file_path, "r") as f:
                    self._data = json.load(f)
            except (json.JSONDecodeError, OSError) as e:
                logger.warning(f"Failed to load batches file, starting fresh: {e}")
                self._data = {"batches": {}, "active_batch": None}

    def _save(self):
        os.makedirs(self._data_dir, exist_ok=True)
        with open(self._file_path, "w") as f:
            json.dump(self._data, f, indent=2)

    def start_batch(self, name: str) -> str:
        batch_id = str(uuid.uuid4())
        self._data["batches"][batch_id] = {
            "id": batch_id,
            "name": name,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "items": [],
            "rolled_back": False,
        }
        self._data["active_batch"] = batch_id
        self._save()
        return batch_id

    def get_active_batch(self) -> str | None:
        return self._data.get("active_batch")

    def record_item(self, batch_id: str | None, entity_type: str, entity_id: int):
        """Record a created item. Uses active batch if batch_id is None."""
        bid = batch_id or self.get_active_batch()
        if not bid or bid not in self._data["batches"]:
            return

        base = ENTITY_ENDPOINTS.get(entity_type)
        if not base:
            logger.warning(f"Unknown entity type for batch tracking: {entity_type}")
            return

        self._data["batches"][bid]["items"].append({
            "type": entity_type,
            "id": entity_id,
            "endpoint": f"{base}/{entity_id}",
            "created_at": datetime.now(timezone.utc).isoformat(),
        })
        self._save()

    def list_batches(self) -> list[dict]:
        return list(self._data["batches"].values())

    async def rollback_batch(self, batch_id: str, client: WorkPulseClient) -> dict:
        """Delete all items in a batch in reverse order.

        Returns a summary with success/failure counts.
        """
        batch = self._data["batches"].get(batch_id)
        if not batch:
            return {"error": f"Batch {batch_id} not found"}
        if batch["rolled_back"]:
            return {"error": f"Batch '{batch['name']}' was already rolled back"}

        succeeded = 0
        failed = 0
        errors: list[str] = []

        for item in reversed(batch["items"]):
            try:
                await client.delete(item["endpoint"])
                succeeded += 1
                logger.info(f"Rolled back {item['type']} id={item['id']}")
            except APIError as e:
                failed += 1
                msg = f"Failed to delete {item['type']} id={item['id']}: {e}"
                errors.append(msg)
                logger.warning(msg)

        batch["rolled_back"] = True
        self._save()

        return {
            "batch_id": batch_id,
            "batch_name": batch["name"],
            "total_items": len(batch["items"]),
            "succeeded": succeeded,
            "failed": failed,
            "errors": errors,
        }

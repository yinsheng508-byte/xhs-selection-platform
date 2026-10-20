"""Shard-routed views of a single process-owned SQLite outbox."""

import json
import time

from xhs_platform.contracts.batch import Batch
from xhs_platform.contracts.core import CoreError
from xhs_platform.outbox.store import Outbox


class SlotOutbox:
    def __init__(self, box, device_id, slots=2):
        self.box, self.device_id, self.slots = box, device_id, slots
        self.shard_id = None

    def bind(self, shard):
        self.shard_id = str(shard["id"])
        self.task_id = str(shard["task_id"])

    def __getattr__(self, name):
        return getattr(self.box, name)

    def _check_shard(self, shard_id):
        if str(shard_id) != self.shard_id:
            raise CoreError("ATTRIBUTION_MISMATCH", "conflict")

    def pending(self, shard_id):
        self._check_shard(shard_id)
        return self.box.pending(shard_id)

    def enqueue(self, body):
        batch = Batch.model_validate(body)
        self._check_shard(batch.shard_id)
        if (
            str(batch.task_id) != self.task_id
            or batch.checkpoint.get("device_id") != self.device_id
        ):
            raise CoreError("ATTRIBUTION_MISMATCH", "conflict")
        for item in [*batch.observations, *batch.results]:
            if item.origin is None or item.origin.device_id != self.device_id:
                raise CoreError("ATTRIBUTION_MISMATCH", "conflict")
        with self.box.mutex:
            # The same RLock covers the quota check and actual durable enqueue.
            exists = self.box.db.execute(
                "SELECT 1 FROM pending_upload WHERE batch_key=? UNION ALL SELECT 1 FROM upload_receipt WHERE batch_key=?",
                (batch.idempotency_key, batch.idempotency_key),
            ).fetchone()
            if not exists:
                rows, size = self.box.db.execute(
                    "SELECT count(*),coalesce(sum(size_bytes),0) FROM pending_upload WHERE json_extract(payload_json,'$.checkpoint.device_id')=?",
                    (self.device_id,),
                ).fetchone()
                if (
                    rows >= max(1, self.box.max_rows // self.slots)
                    or size + len(body_json(batch)) > self.box.max_bytes // self.slots
                ):
                    raise CoreError("OUTBOX_BACKPRESSURE", "technical")
            return self.box.enqueue(body)

    def take(self):
        if self.shard_id is None:
            raise CoreError("ATTRIBUTION_MISMATCH", "conflict")
        with self.box.mutex, self.box.db:
            row = self.box.db.execute(
                "SELECT * FROM pending_upload WHERE shard_id=? AND state='pending' AND next_retry_at<=? ORDER BY created_at,batch_key LIMIT 1",
                (self.shard_id, time.time()),
            ).fetchone()
            if row is None:
                return None
            self.box.db.execute(
                "UPDATE pending_upload SET state='sending' WHERE batch_key=?", (row["batch_key"],)
            )
            return dict(row)

    def upload_once(self, client):
        return Outbox.upload_once(self, client)

    def checkpoint(self, shard_id, device_id):
        self._check_shard(shard_id)
        with self.box.mutex:
            row = self.box.db.execute(
                "SELECT * FROM task_checkpoint WHERE shard_id=? ORDER BY updated_at DESC,local_revision DESC LIMIT 1",
                (str(shard_id),),
            ).fetchone()
            if row is None:
                return None
            if row["task_id"] != self.task_id:
                raise CoreError("ATTRIBUTION_MISMATCH", "conflict")
            return dict(row) | {"checkpoint_json": json.loads(row["checkpoint_json"])}

    def summary(self):
        with self.box.mutex:
            rows, size, blocked = self.box.db.execute(
                "SELECT count(*),coalesce(sum(size_bytes),0),coalesce(sum(state='blocked'),0) FROM pending_upload WHERE json_extract(payload_json,'$.checkpoint.device_id')=?",
                (self.device_id,),
            ).fetchone()
            return {"pending_count": rows, "pending_bytes": size, "blocked_count": blocked}


def body_json(batch):
    from xhs_platform.contracts.core import canonical

    return canonical(batch).encode()

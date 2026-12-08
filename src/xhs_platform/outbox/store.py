from xhs_platform.core import filelock as fcntl
import json
import os
import shutil
import sqlite3
import threading
import time
from pathlib import Path

import httpx

from xhs_platform.contracts.batch import Batch
from xhs_platform.contracts.core import CoreError, canonical, platform_id


class Outbox:
    def __init__(
        self, path, max_rows=10000, max_bytes=64 * 1024 * 1024, min_free_bytes=100 * 1024 * 1024
    ):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.max_rows = max_rows
        self.max_bytes = max_bytes
        self.min_free_bytes = min_free_bytes
        self.mutex = threading.RLock()
        self.owner = os.open(str(self.path) + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(self.owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(self.owner)
            raise CoreError("RESOURCE_BUSY") from None
        try:
            if not self.path.exists():
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
                os.close(fd)
            self.db = sqlite3.connect(self.path, timeout=5, check_same_thread=False)
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA busy_timeout=5000")
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1):
                raise CoreError("CONTRACT_VERSION_UNSUPPORTED", "validation")
            self.db.executescript("""
            CREATE TABLE IF NOT EXISTS task_checkpoint(shard_id TEXT NOT NULL,device_id TEXT NOT NULL,task_id TEXT NOT NULL,origin_attempt_id TEXT NOT NULL,
                schema_version TEXT NOT NULL,local_revision INTEGER NOT NULL,center_confirmed_revision INTEGER NOT NULL DEFAULT 0,checkpoint_json TEXT NOT NULL,updated_at REAL NOT NULL,
                PRIMARY KEY(shard_id,device_id));
            CREATE TABLE IF NOT EXISTS pending_upload(batch_key TEXT PRIMARY KEY,task_id TEXT NOT NULL,shard_id TEXT NOT NULL,origin_attempt_id TEXT NOT NULL,
                contract_version TEXT NOT NULL,payload_json TEXT NOT NULL,payload_digest TEXT NOT NULL,state TEXT NOT NULL CHECK(state IN ('pending','sending','blocked')),
                attempts INTEGER NOT NULL DEFAULT 0,next_retry_at REAL NOT NULL DEFAULT 0,last_error TEXT,created_at REAL NOT NULL,size_bytes INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS upload_receipt(batch_key TEXT PRIMARY KEY,payload_digest TEXT NOT NULL,receipt_json TEXT NOT NULL,confirmed_at REAL NOT NULL);
            PRAGMA user_version=1;
            """)
            with self.db:
                self.db.execute("UPDATE pending_upload SET state='pending' WHERE state='sending'")
        except Exception:
            if hasattr(self, "db"):
                self.db.close()
            os.close(self.owner)
            raise

    def close(self):
        with self.mutex:
            self.db.close()
            os.close(self.owner)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def enqueue(self, body):
        batch = Batch.model_validate(body)
        payload = canonical(batch)
        key = batch.idempotency_key
        hash_ = batch.payload_digest()
        with self.mutex, self.db:
            old = self.db.execute(
                "SELECT payload_digest FROM pending_upload WHERE batch_key=? UNION ALL SELECT payload_digest FROM upload_receipt WHERE batch_key=?",
                (key, key),
            ).fetchone()
            if old:
                if old[0] != hash_:
                    raise CoreError("IDEMPOTENCY_CONFLICT")
                return key
            size = len(payload.encode())
            rows, bytes_ = self.db.execute(
                "SELECT count(*),coalesce(sum(size_bytes),0) FROM pending_upload"
            ).fetchone()
            if (
                rows >= self.max_rows
                or bytes_ + size > self.max_bytes
                or shutil.disk_usage(self.path.parent).free < self.min_free_bytes
            ):
                raise CoreError("OUTBOX_BACKPRESSURE", "technical")
            origin = batch.observations[0].origin if batch.observations else None
            if origin is None:
                device_id = platform_id(batch.checkpoint.get("device_id"))
                origin_attempt_id = batch.attempt_id
            else:
                device_id = origin.device_id
                origin_attempt_id = origin.attempt_id
            checkpoint = canonical(batch.checkpoint)
            self.db.execute(
                "INSERT INTO pending_upload(batch_key,task_id,shard_id,origin_attempt_id,contract_version,payload_json,payload_digest,state,created_at,size_bytes) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    key,
                    str(batch.task_id),
                    str(batch.shard_id),
                    str(origin_attempt_id),
                    batch.contract_version,
                    payload,
                    hash_,
                    "pending",
                    time.time(),
                    size,
                ),
            )
            self.db.execute(
                """INSERT INTO task_checkpoint(shard_id,device_id,task_id,origin_attempt_id,schema_version,local_revision,checkpoint_json,updated_at)
                VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(shard_id,device_id) DO UPDATE SET local_revision=MAX(local_revision,excluded.local_revision),checkpoint_json=CASE WHEN excluded.local_revision>=local_revision THEN excluded.checkpoint_json ELSE checkpoint_json END,updated_at=excluded.updated_at""",
                (
                    str(batch.shard_id),
                    device_id,
                    str(batch.task_id),
                    str(origin_attempt_id),
                    batch.contract_version,
                    batch.checkpoint_revision + 1,
                    checkpoint,
                    time.time(),
                ),
            )
        return key

    def checkpoint(self, shard_id, device_id):
        with self.mutex:
            item = self.db.execute(
                "SELECT * FROM task_checkpoint WHERE shard_id=? AND device_id=?",
                (str(shard_id), device_id),
            ).fetchone()
            return (
                dict(item) | {"checkpoint_json": json.loads(item["checkpoint_json"])}
                if item
                else None
            )

    def save_checkpoint(self, shard_id, device_id, task_id, attempt_id, state, center_revision=0):
        value = canonical(state)
        if len(value.encode()) > 1024 * 1024:
            raise CoreError("OUTBOX_BACKPRESSURE", "technical")
        with self.mutex, self.db:
            self.db.execute(
                """INSERT INTO task_checkpoint VALUES(?,?,?,?,?,?,?,?,?)
                ON CONFLICT(shard_id,device_id) DO UPDATE SET
                origin_attempt_id=excluded.origin_attempt_id,local_revision=local_revision+1,
                checkpoint_json=excluded.checkpoint_json,
                center_confirmed_revision=MAX(center_confirmed_revision,excluded.center_confirmed_revision),
                updated_at=excluded.updated_at""",
                (
                    str(shard_id),
                    device_id,
                    str(task_id),
                    str(attempt_id),
                    "1.0",
                    1,
                    center_revision,
                    value,
                    time.time(),
                ),
            )

    def pending(self, shard_id):
        with self.mutex:
            return [
                dict(r)
                for r in self.db.execute(
                    "SELECT * FROM pending_upload WHERE shard_id=? ORDER BY created_at,batch_key",
                    (str(shard_id),),
                )
            ]

    def take(self):
        with self.mutex, self.db:
            row = self.db.execute(
                "SELECT * FROM pending_upload WHERE state='pending' AND next_retry_at<=? ORDER BY created_at,batch_key LIMIT 1",
                (time.time(),),
            ).fetchone()
            if not row:
                return None
            self.db.execute(
                "UPDATE pending_upload SET state='sending' WHERE batch_key=?", (row["batch_key"],)
            )
            return dict(row)

    def ack(self, key, receipt):
        with self.mutex, self.db:
            row = self.db.execute(
                "SELECT * FROM pending_upload WHERE batch_key=?", (key,)
            ).fetchone()
            if not row:
                old = self.db.execute(
                    "SELECT receipt_json FROM upload_receipt WHERE batch_key=?", (key,)
                ).fetchone()
                if old and json.loads(old[0]) == receipt:
                    return
                raise CoreError("IDEMPOTENCY_CONFLICT")
            if (
                receipt.get("status") != "committed"
                or receipt.get("idempotency_key") != key
                or receipt.get("payload_digest") != row["payload_digest"]
                or receipt.get("task_id") != row["task_id"]
                or receipt.get("shard_id") != row["shard_id"]
            ):
                raise CoreError("IDEMPOTENCY_CONFLICT")
            self.db.execute(
                "INSERT INTO upload_receipt VALUES(?,?,?,?)",
                (key, row["payload_digest"], canonical(receipt), time.time()),
            )
            self.db.execute(
                "UPDATE task_checkpoint SET center_confirmed_revision=MAX(center_confirmed_revision,?) WHERE shard_id=?",
                (receipt["checkpoint_revision"], row["shard_id"]),
            )
            self.db.execute("DELETE FROM pending_upload WHERE batch_key=?", (key,))

    def failed(self, key, code, blocked=False):
        with self.mutex, self.db:
            row = self.db.execute(
                "SELECT attempts FROM pending_upload WHERE batch_key=?", (key,)
            ).fetchone()
            if not row:
                return
            tries = row[0] + 1
            self.db.execute(
                "UPDATE pending_upload SET state=?,attempts=?,next_retry_at=?,last_error=? WHERE batch_key=?",
                (
                    "blocked" if blocked or tries >= 5 else "pending",
                    tries,
                    time.time() + min(60, 2 ** (tries - 1)),
                    code,
                    key,
                ),
            )
            return "blocked" if blocked or tries >= 5 else "retry_wait"

    def retry(self, key):
        with self.mutex, self.db:
            self.db.execute(
                "UPDATE pending_upload SET state='pending',attempts=0,next_retry_at=0 WHERE batch_key=?",
                (key,),
            )

    def rebind(self, key, agent_id, attempt_id, token):
        with self.mutex, self.db:
            row = self.db.execute(
                "SELECT payload_json,payload_digest FROM pending_upload WHERE batch_key=?", (key,)
            ).fetchone()
            if row is None:
                raise CoreError("INVALID_PAYLOAD", "validation")
            body = json.loads(row[0])
            body.update(agent_id=str(agent_id), attempt_id=str(attempt_id), lease_token=token)
            if Batch.model_validate(body).payload_digest() != row[1]:
                raise CoreError("IDEMPOTENCY_CONFLICT")
            self.db.execute(
                "UPDATE pending_upload SET payload_json=?,state='blocked' WHERE batch_key=?",
                (canonical(body), key),
            )
            return body  # Caller must POST recover-upload and only then retry this key.

    def upload_once(self, client):
        row = self.take()
        if row is None:
            return None
        body = json.loads(row["payload_json"])
        key = row["batch_key"]
        try:
            response = client.post(
                "/api/v1/shards/" + row["shard_id"] + "/observations:batch", json=body
            )
            if response.status_code != 200:
                code = response.json().get("error", {}).get("code", "UPLOAD_FAILED")
                self.failed(key, code, blocked=response.status_code in (400, 409, 413))
                return {
                    "status": "blocked"
                    if response.status_code in (400, 409, 413)
                    else "retry_wait",
                    "code": code,
                }
            receipt = response.json()
            self.ack(key, receipt)
            return receipt
        except (httpx.HTTPError, ValueError):
            status = self.failed(key, "UPLOAD_TIMEOUT")
            return {"status": status, "code": "UPLOAD_TIMEOUT"}
        except CoreError:
            self.failed(key, "INVALID_RECEIPT", True)
            raise

    def complete_shard(self, client, shard_id, auth):
        with self.mutex:
            pending = self.db.execute(
                "SELECT count(*) FROM pending_upload WHERE shard_id=?", (str(shard_id),)
            ).fetchone()[0]
        if pending:
            raise CoreError(
                "OUTBOX_PENDING", "conflict", message="Confirm all local uploads before completion"
            )
        return client.post("/api/v1/shards/" + str(shard_id) + "/complete", json=auth)

    def summary(self):
        with self.mutex:
            pending, bytes_, blocked = self.db.execute(
                "SELECT count(*),coalesce(sum(size_bytes),0),coalesce(sum(state='blocked'),0) FROM pending_upload"
            ).fetchone()
            return {"pending_count": pending, "pending_bytes": bytes_, "blocked_count": blocked}

    def backup(self, destination):
        path = Path(destination)
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        try:
            with self.mutex, sqlite3.connect(path) as target:
                self.db.backup(target)
        except Exception:
            path.unlink()
            raise
        return path

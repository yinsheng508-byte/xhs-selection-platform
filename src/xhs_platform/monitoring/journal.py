"""Bounded response receipts. PostgreSQL remains the business truth."""

import base64
import hashlib
import json
import os
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from xhs_platform.contracts.core import digest
from xhs_platform.monitoring.models import FetchMetadata, FetchResponse


class ResponseJournal:
    def __init__(self, root, *, max_bytes=256 * 1024 * 1024):
        self.root, self.max_bytes = Path(root), max_bytes
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.reserved = 0

    def used_bytes(self):
        # Include interrupted atomic writes as well as unconfirmed receipts.
        return sum(p.stat().st_size for p in self.root.rglob("*") if p.is_file())

    @contextmanager
    def reservation(self):
        # Reserve before any request; a full journal must stop new sampling.
        size = 6 * 1024 * 1024
        used = self.used_bytes()
        if used + self.reserved + size > self.max_bytes:
            raise RuntimeError("MONITOR_RESPONSE_JOURNAL_FULL")
        self.reserved += size
        try:
            yield
        finally:
            self.reserved -= size

    def path(self, task_id, kind, target):
        return self.root / (digest([str(task_id), kind, target]) + ".json")

    def put(self, task_id, attempt_id, response):
        entry = {
            "task_id": str(task_id),
            "attempt_id": str(attempt_id),
            "target_type": response.target_type,
            "target_id": response.target_id,
            "metadata": response.metadata.model_dump(mode="json"),
            "body": base64.b64encode(response.body).decode(),
            "body_sha256": hashlib.sha256(response.body).hexdigest(),
            "error": response.error.model_dump(mode="json") if response.error else None,
        }
        path = self.path(task_id, response.target_type, response.target_id)
        data = json.dumps(entry, ensure_ascii=False).encode()
        old_size = path.stat().st_size if path.exists() else 0
        if self.used_bytes() - old_size + len(data) > self.max_bytes:
            raise RuntimeError("MONITOR_RESPONSE_JOURNAL_FULL")
        temp = path.with_suffix("." + uuid4().hex + ".tmp")
        try:
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp, path)
            folder = os.open(self.root, os.O_RDONLY)
            try:
                os.fsync(folder)
            finally:
                os.close(folder)
        finally:
            temp.unlink(missing_ok=True)

    def get(self, task_id, attempt_id, kind, target):
        path = self.path(task_id, kind, target)
        if not path.exists():
            return None
        row = json.loads(path.read_text())
        body = base64.b64decode(row["body"], validate=True)
        if hashlib.sha256(body).hexdigest() != row["body_sha256"]:
            raise RuntimeError("MONITOR_RESPONSE_JOURNAL_CORRUPT")
        meta = FetchMetadata.model_validate(row["metadata"])
        if (
            row["attempt_id"] != str(attempt_id)
            or meta.finished_at is None
            or (datetime.now(UTC) - meta.finished_at).total_seconds() > 600
        ):
            archive = self.root / "unconfirmed"
            archive.mkdir(exist_ok=True, mode=0o700)
            # Preserve original attribution; never pretend a new lease took this sample.
            os.replace(path, archive / (path.stem + "." + uuid4().hex + ".json"))
            return None
        from xhs_platform.contracts.core import Error

        return FetchResponse(
            kind, target, body, meta, Error.model_validate(row["error"]) if row["error"] else None
        )

    def ack(self, task_id, kind, target):
        self.path(task_id, kind, target).unlink(missing_ok=True)

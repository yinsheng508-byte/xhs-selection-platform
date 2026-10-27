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
            # Keep the original receipt in place until an operator/offline
            # reconciliation proves its original-attempt fact. Never silently
            # convert an unconfirmed response into a fresh network request.
            raise RuntimeError('MONITOR_RESPONSE_JOURNAL_RECONCILIATION_REQUIRED')
        from xhs_platform.contracts.core import Error

        return FetchResponse(
            kind, target, body, meta, Error.model_validate(row["error"]) if row["error"] else None
        )

    def ack(self, task_id, kind, target):
        self.path(task_id, kind, target).unlink(missing_ok=True)

    def quarantine(self, task_id, kind, target):
        """Move an unreadable or unconfirmed receipt aside so it cannot block
        the shard. The receipt is preserved under ``unconfirmed/`` for offline
        reconciliation (see ``reconcile_committed``) — never silently deleted."""
        path = self.path(task_id, kind, target)
        if not path.exists():
            return None
        archive = self.root / "unconfirmed"
        archive.mkdir(parents=True, exist_ok=True, mode=0o700)
        dest = archive / (path.stem + "." + uuid4().hex + ".json")
        path.replace(dest)
        return dest


def reconcile_committed(engine,root,*,limit=100):
    """Acknowledge only a fact committed with this receipt's original attribution."""
    from sqlalchemy import select,insert
    from xhs_platform.monitoring.observations import TABLES,KEYS
    from xhs_platform.db.catalog_schema import operation_audits
    root=Path(root);result={'acknowledged':0,'unconfirmed':0,'invalid':0}
    if not root.is_dir():return result
    archive=root/'unconfirmed'
    archived=list(archive.glob('*.json')) if archive.is_dir() and not archive.is_symlink() else []
    paths=(list(root.glob('*.json'))+archived)[:limit]
    for path in paths:
        if path.is_symlink():continue
        try:
            row=json.loads(path.read_text());kind=row['target_type'];obs=TABLES[kind]
            body=base64.b64decode(row['body'],validate=True)
            if hashlib.sha256(body).hexdigest()!=row['body_sha256']:raise ValueError()
            with engine.begin() as conn:
                committed=conn.scalar(select(obs.c.id).where(obs.c.task_id==row['task_id'],
                    obs.c.attempt_id==row['attempt_id'],obs.c[KEYS[kind]]==row['target_id'],
                    obs.c.response_sha256==row['body_sha256']).limit(1))
                if not committed:result['unconfirmed']+=1;continue
                conn.execute(insert(operation_audits).values(operation_type='monitor_journal_confirmed',actor_type='system',
                    target_type=kind,target_ref=row['target_id'],summary=json.dumps({'observation_id':committed,
                        'original_task_id':row['task_id'],'original_attempt_id':row['attempt_id'],'body_sha256':row['body_sha256']}),
                    affected_rows=1,result='success'))
            path.unlink();result['acknowledged']+=1
        except (ValueError,KeyError,OSError,TypeError):result['invalid']+=1
    return result

"""Expire only confirmed new daily bodies; facts and legacy evidence stay intact."""

import hashlib
import json
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import insert, select

from xhs_platform.db.catalog_schema import evidence_files, operation_audits
from xhs_platform.monitoring.targets import SHANGHAI


def expire_bodies(engine, root, *, limit=1000, now=None):
    """Called between shards under the existing worker's global advisory lock."""
    now = now or datetime.now(UTC)
    root = Path(root).resolve()
    directory = root / "evidence/monitoring-daily"
    result = {"deleted": 0, "bytes": 0}
    if (not directory.is_dir() or directory.is_symlink()
            or not directory.resolve().is_relative_to(root)):
        return result
    today = now.astimezone(SHANGHAI).date()
    candidates = {}
    for folder in sorted(directory.iterdir()):
        if not folder.is_dir() or folder.is_symlink():
            continue
        try:
            if date.fromisoformat(folder.name) >= today:
                continue
        except ValueError:
            continue
        for path in folder.glob("*.body"):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                candidates[UUID(path.stem)] = path
            except ValueError:
                continue
            if len(candidates) >= limit:
                break
        if len(candidates) >= limit:
            break
    if not candidates:
        return result
    digest = hashlib.sha256()
    with engine.begin() as conn:
        rows = conn.execute(select(evidence_files).where(
            evidence_files.c.id.in_(candidates),
            evidence_files.c.kind == "monitor_http_daily",
            evidence_files.c.delete_after <= now,
        )).mappings()
        for row in rows:
            path = candidates[row["id"]]
            if str(path.relative_to(root)) != row["relative_path"]:
                continue
            # Files without a committed matching receipt are never removed.
            size = path.stat().st_size
            path.unlink()
            digest.update(f"{row['id']}:{row['sha256']}\n".encode())
            result["deleted"] += 1
            result["bytes"] += size
        if result["deleted"]:
            conn.execute(insert(operation_audits).values(
                operation_type="monitor_body_expiry", actor_type="system",
                target_type="evidence", target_ref=today.isoformat(),
                summary=json.dumps({**result, "policy": "next Shanghai day",
                                    "receipts_sha256": digest.hexdigest()}),
                affected_rows=result["deleted"], result="success",
            ))
    return result

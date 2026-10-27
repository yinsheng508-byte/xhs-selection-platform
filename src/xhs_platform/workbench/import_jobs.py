"""Durable bounded file imports using existing audit receipts and scheduler."""
import json
import os
from pathlib import Path
from uuid import uuid4

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert

from xhs_platform.db.catalog_schema import operation_audits as audits
from .imports import store_batch

REGISTERED = "catalog_import_registered"
CHUNK = "catalog_import_chunk"
COMPLETED = "catalog_import_completed"


def event(conn, operation, key, data, *, count=1):
    conn.execute(insert(audits).values(operation_type=operation, actor_type="system",
        target_type="catalog_import", target_ref=key, summary=json.dumps(data, default=str),
        affected_rows=count, result="success"))


def register(engine, root, parsed, operator):
    directory = Path(root) / "imports/catalog"
    directory.mkdir(parents=True, exist_ok=True)
    batch = parsed["batch_id"]
    path = directory / (batch + ".json")
    temporary = directory / (uuid4().hex + ".tmp")
    try:
        with temporary.open("x") as out:
            os.chmod(temporary, 0o600)
            json.dump({"parsed": parsed, "operator_id": operator["id"]}, out, default=str)
            out.flush(); os.fsync(out.fileno())
        # Content hash is the existing file identity; concurrent duplicates are equivalent.
        if not path.exists(): temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": "catalog-import:"+batch})
        if not conn.scalar(select(audits.c.id).where(audits.c.operation_type == REGISTERED,
                audits.c.target_ref == batch).limit(1)):
            event(conn, REGISTERED, batch, {k: parsed[k] for k in (
                "batch_id", "filename", "kind", "total", "duplicate", "ignored_columns")})
    return status(engine, root, batch)


def status(engine, root, batch):
    path = Path(root) / "imports/catalog" / (batch + ".json")
    with engine.connect() as conn:
        metadata = conn.scalar(select(audits.c.summary).where(audits.c.operation_type == REGISTERED,
            audits.c.target_ref == batch).limit(1))
        if metadata is None:
            return None
        parts = list(conn.scalars(select(audits.c.summary).where(audits.c.operation_type == CHUNK,
            audits.c.target_ref.startswith(batch+":"))))
        complete = conn.scalar(select(audits.c.id).where(audits.c.operation_type == COMPLETED,
            audits.c.target_ref == batch).limit(1)) is not None
    parsed = json.loads(path.read_text())["parsed"]
    totals = {"inserted": 0, "existing": 0, "processed": 0}
    errors = list(parsed["errors"])
    for part in parts:
        item = json.loads(part)
        for key in totals: totals[key] += item[key]
        errors += item["errors"]
    return json.loads(metadata) | totals | {"invalid": len(errors), "errors": errors,
        "complete": complete, "status": "completed" if complete else "queued",
        "format": "xhs-catalog-job-v1"}


def pending(engine):
    done = audits.alias("import_done")
    with engine.connect() as conn:
        return list(conn.scalars(select(audits.c.target_ref).where(
            audits.c.operation_type == REGISTERED,
            ~select(done.c.id).where(done.c.operation_type == COMPLETED,
                done.c.target_ref == audits.c.target_ref).exists()).order_by(audits.c.id).limit(50)))


def process_pending(engine, root, *, limit=2):
    processed = 0
    for batch in pending(engine):
        content = json.loads((Path(root)/"imports/catalog"/(batch+".json")).read_text())
        parsed = content["parsed"]; records = list(parsed["records"].items())
        for offset in range(0, len(records), 500):
            key = f"{batch}:{offset}"
            with engine.begin() as conn:
                conn.execute(text("SET LOCAL lock_timeout='1s'"))
                conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": "catalog-import:"+batch})
                if conn.scalar(select(audits.c.id).where(audits.c.operation_type == CHUNK,
                        audits.c.target_ref == key).limit(1)):
                    continue
                part = dict(parsed, records=dict(records[offset:offset+500]), errors=[])
                result = store_batch(conn, part, {"id": content["operator_id"]})
                event(conn, CHUNK, key, {"processed": len(part["records"]), **result})
            processed += 1
            if processed >= limit: return {"chunks": processed}
        with engine.begin() as conn:
            conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": "catalog-import:"+batch})
            if not conn.scalar(select(audits.c.id).where(audits.c.operation_type == COMPLETED,
                    audits.c.target_ref == batch).limit(1)):
                event(conn, COMPLETED, batch, {"status": "completed"})
    return {"chunks": processed}


def list_jobs(engine, root):
    with engine.connect() as conn:
        ids = list(conn.scalars(select(audits.c.target_ref).where(audits.c.operation_type == REGISTERED)
            .order_by(audits.c.id.desc()).limit(50)))
    return {"items": [status(engine, root, batch) for batch in ids]}

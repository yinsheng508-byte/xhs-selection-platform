"""Build bounded C2 monitor tasks from the two independent target lists."""

import hashlib
import os
from datetime import datetime, time, timedelta

from sqlalchemy import any_, cast, func, select, update
from sqlalchemy.dialects.postgresql import ARRAY

from xhs_platform.contracts.core import CoreError
from xhs_platform.db.task_schema import tasks
from xhs_platform.monitoring.targets import KEYS, SHANGHAI, TABLES
from xhs_platform.tasks.service import create_task

TASK_TYPES = {"goods": "monitor_goods_run", "shop": "monitor_shops_run"}
SHARD_SIZE = 100


def latest_slot(at: datetime) -> datetime:
    if at.tzinfo is None:
        raise CoreError("INVALID_PAYLOAD", "validation", message="at must include timezone")
    local = at.astimezone(SHANGHAI)
    hour = int(os.environ.get("XHS_MONITOR_SCHEDULE_HOUR", "0"))
    slot_time = time(hour)
    day = local.date() if local.time() >= slot_time else local.date() - timedelta(days=1)
    return datetime.combine(day, slot_time, SHANGHAI)


def _schedule_next(slot: datetime) -> datetime:
    return datetime.combine(
        slot.astimezone(SHANGHAI).date() + timedelta(days=1), slot.astimezone(SHANGHAI).time(), SHANGHAI
    )


def _plan(conn, kind: str, *, slot: datetime | None, key: str, at: datetime, ids=None):
    if kind not in TABLES:
        raise CoreError("INVALID_PAYLOAD", "validation")
    table, platform_key = TABLES[kind], KEYS[kind]
    conn.execute(select(func.pg_advisory_xact_lock(func.hashtext(key))))
    existing = conn.execute(select(tasks).where(tasks.c.idempotency_key == key)).mappings().first()
    if existing is not None:
        old_ids = existing["request_json"]["target_ids"]
        if ids is not None and sorted(existing["request_json"]["requested_ids"] or []) != sorted(
            set(ids)
        ):
            raise CoreError("IDEMPOTENCY_CONFLICT")
        return {
            "kind": kind,
            "task_id": existing["id"],
            "planned": len(old_ids),
            "shards": existing["total_shards"],
            "slot": slot,
            "already_planned": True,
        }
    conditions = [table.c.status == "active"]
    if slot is not None:
        conditions.append(table.c.next_scheduled_slot <= slot)
    if ids is not None:
        if not ids:
            raise CoreError("INVALID_PAYLOAD", "validation", message="Empty manual target list")
        conditions.append(table.c[platform_key] == any_(cast(list(set(ids)), ARRAY(table.c[platform_key].type))))
    rows = list(
        conn.execute(
            select(table)
            .where(*conditions)
            .order_by(table.c.next_scheduled_slot, table.c.id)
            .with_for_update()
        ).mappings()
    )
    selected = [row for row in rows if row["next_retry_at"] is None or row["next_retry_at"] <= at]
    cooled = len(rows) - len(selected)
    target_ids = [row[platform_key] for row in selected]
    items = {
        f"{kind}-{index // SHARD_SIZE:05d}": {
            "target_ids": target_ids[index : index + SHARD_SIZE],
            "target": len(target_ids[index : index + SHARD_SIZE]),
            "target_type": kind,
            "scheduled_slot": slot.isoformat() if slot else None,
        }
        for index in range(0, len(target_ids), SHARD_SIZE)
    }
    if not items:
        return {"kind": kind, "task_id": None, "planned": 0, "cooled": cooled, "slot": slot}
    task_id = create_task(
        conn,
        TASK_TYPES[kind],
        {
            "kind": kind,
            "slot": slot.isoformat() if slot else None,
            "target_ids": target_ids,
            "requested_ids": sorted(set(ids)) if ids is not None else None,
        },
        key,
        items,
        requested_by="monitoring",
    )
    if slot is not None:
        conn.execute(
            update(table)
            .where(table.c.id == any_(cast([row["id"] for row in selected], ARRAY(table.c.id.type))))
            .values(last_scheduled_slot=slot, next_scheduled_slot=_schedule_next(slot))
        )
    return {
        "kind": kind,
        "task_id": task_id,
        "planned": len(target_ids),
        "cooled": cooled,
        "shards": len(items),
        "slot": slot,
        "catch_up": slot is not None and at.astimezone(SHANGHAI).date() > slot.date(),
    }


def create_due(conn, *, kind: str, at: datetime | None = None):
    """One latest natural-day slot, never replaying every missed day."""
    at = at or conn.scalar(select(func.clock_timestamp()))
    slot = latest_slot(at)
    key = f"monitor-due:{kind}:{slot.isoformat()}"
    plan = _plan(conn, kind, slot=slot, key=key, at=at)
    if plan.get('already_planned'):
        # Keep the frozen first cohort; cooled or newly due members get a supplement.
        table, platform_key = TABLES[kind], KEYS[kind]
        ids = list(conn.scalars(select(table.c[platform_key]).where(
            table.c.status == 'active', table.c.next_scheduled_slot <= slot,
            (table.c.next_retry_at.is_(None) | (table.c.next_retry_at <= at))
        ).order_by(table.c.id)))
        if ids:
            suffix = hashlib.sha256('\n'.join(sorted(ids)).encode()).hexdigest()[:24]
            return _plan(conn, kind, slot=slot, key=key+':supplement:'+suffix, at=at, ids=ids)
    return plan


def create_manual(conn, *, kind: str, idempotency_key: str, target_ids: list[str] | None = None):
    if not idempotency_key or len(idempotency_key) > 200:
        raise CoreError("INVALID_PAYLOAD", "validation")
    at = conn.scalar(select(func.clock_timestamp()))
    return _plan(
        conn,
        kind,
        slot=None,
        key=f"monitor-manual:{kind}:{idempotency_key}",
        at=at,
        ids=target_ids,
    )

"""Frozen daily cohort accounting; global pauses never invent per-object failures."""
import hashlib

from sqlalchemy import Text, any_, cast, func, select
from sqlalchemy.dialects.postgresql import ARRAY, distinct_on

from xhs_platform.db.task_schema import tasks, shards
from .observations import TABLES as OBS
from .targets import TABLES, KEYS
from .runs import latest_slot

STATES = ("valid", "unavailable", "user_exited", "risk_waiting", "technical_failed", "attempted_waiting", "no_result")


def cohort_report(conn, kind, *, at=None, include_items=False):
    at = at or conn.scalar(select(func.clock_timestamp()))
    slot = latest_slot(at)
    task = conn.execute(select(tasks).where(tasks.c.idempotency_key ==
        f"monitor-due:{kind}:{slot.isoformat()}")).mappings().first()
    if task is None:
        return {"slot": slot.isoformat(), "planned": 0, "counts": dict.fromkeys(STATES, 0), "task_status": "not_planned"}
    ids = sorted(set(task["request_json"]["target_ids"]))
    obs, target, key = OBS[kind], TABLES[kind], KEYS[kind]
    member = obs.c[key] == any_(cast(ids, ARRAY(Text())))
    window = [member, obs.c.origin == "native_monitor", obs.c.producer_observed_at >= slot,
              obs.c.producer_observed_at <= at]
    valid = set(conn.scalars(select(obs.c[key]).where(*window,
        obs.c.fetch_status.in_(("success", "partial_success")), obs.c.sales_value.is_not(None))))
    latest = {r[key]: r for r in conn.execute(select(obs).where(*window)
        .ext(distinct_on(obs.c[key])).order_by(obs.c[key], obs.c.producer_observed_at.desc(), obs.c.id.desc())).mappings()}
    current = dict(conn.execute(select(target.c[key], target.c.status).where(
        target.c[key] == any_(cast(ids, ARRAY(Text()))))).all())
    shard_states = dict(conn.execute(select(shards.c.id, shards.c.status).where(shards.c.task_id == task["id"])).all())
    counts = dict.fromkeys(STATES, 0); items = []
    for pid in ids:
        last = latest.get(pid)
        if pid in valid: state = "valid"
        elif current.get(pid) == "unavailable" or last and last["fetch_status"] == "unavailable": state = "unavailable"
        elif current.get(pid) in ("paused", "removed"): state = "user_exited"
        elif last and last["fetch_status"] == "risk": state = "risk_waiting"
        elif last and last["fetch_status"] == "failed" and shard_states.get(last["shard_id"]) in ("failed", "partial_completed", "completed"): state = "technical_failed"
        elif last: state = "attempted_waiting"
        else: state = "no_result"
        counts[state] += 1
        if include_items: items.append({"platform_id": pid, "state": state})
    assert sum(counts.values()) == len(ids)
    result = {"slot": slot.isoformat(), "task_id": str(task["id"]), "task_status": task["status"],
        "planned": len(ids), "valid": counts["valid"], "counts": counts,
        "cohort_sha256": hashlib.sha256("\n".join(ids).encode()).hexdigest(), "state_as_of": at}
    if include_items: result["items"] = items
    return result

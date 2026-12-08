import secrets
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from xhs_platform.catalog.store import audit
from xhs_platform.contracts.core import CoreError, Error, digest
from xhs_platform.contracts.tasks import ExecutionContext
from xhs_platform.db.receipt_schema import receipts
from xhs_platform.db.task_schema import agents, attempts, shards, tasks

TYPES = {
    "collect_goods": "mobile_collection",
    "collect_notes": "mobile_collection",
    "collect_note_comments": "mobile_collection",
    "collect_shop_goods": "mobile_collection",
    "monitor_goods_run": "web_monitor",
    "monitor_shops_run": "web_monitor",
    "recalculate_metrics": "calculation",
}
ACTIVE = {"leased", "running"}
TERMINAL = {"completed", "partial_completed", "failed", "cancelled"}


def now(conn):
    return conn.scalar(select(func.clock_timestamp()))


def row(conn, table, id, lock=False, *, columns=None):
    query = select(*(columns if columns is not None else (table,))).where(table.c.id == id)
    if lock:
        query = query.with_for_update()
    result = conn.execute(query).mappings().first()
    if result is None:
        raise CoreError("INVALID_PAYLOAD", "validation", message="Unknown identity")
    return dict(result)


def create_task(
    conn, task_type, request, idempotency_key, items, requested_by="codex", request_text=None
):
    if task_type not in TYPES or not items:
        raise CoreError("INVALID_PAYLOAD", "validation")
    body = {
        "task_type": task_type,
        "request": request,
        "items": items,
        "requested_by": requested_by,
        "request_text": request_text,
    }
    key_digest = digest(body)
    task_id = uuid4()
    inserted = conn.scalar(
        insert(tasks)
        .values(
            id=task_id,
            task_type=task_type,
            request_json=request,
            request_digest=key_digest,
            idempotency_key=idempotency_key,
            total_shards=len(items),
            requested_by=requested_by,
            request_text=request_text,
        )
        .on_conflict_do_nothing(index_elements=["idempotency_key"])
        .returning(tasks.c.id)
    )
    if inserted is None:
        old = (
            conn.execute(select(tasks).where(tasks.c.idempotency_key == idempotency_key))
            .mappings()
            .one()
        )
        if old["request_digest"] != key_digest:
            raise CoreError("IDEMPOTENCY_CONFLICT")
        return old["id"]
    for key, payload in items.items():
        conn.execute(
            insert(shards).values(
                id=uuid4(),
                task_id=task_id,
                shard_key=key,
                shard_type=task_type,
                payload_json=payload,
                capability_required=TYPES[task_type],
            )
        )
    audit(
        conn,
        "task_create",
        "Create declarative task",
        len(items),
        target_type="task",
        target_ref=str(task_id),
    )
    return task_id


def aggregate(conn, task_id):
    task = row(conn, tasks, task_id, columns=(tasks.c.status, tasks.c.started_at))
    rows = list(conn.execute(select(shards.c.status, shards.c.success_count)
                             .where(shards.c.task_id == task_id)).mappings())
    statuses = {r["status"] for r in rows}
    status = task["status"]
    if status not in ("paused", "cancelled"):
        if statuses == {"completed"}:
            status = "completed"
        elif statuses <= TERMINAL:
            status = (
                "partial_completed"
                if any(
                    r["success_count"] or r["status"] in ("completed", "partial_completed")
                    for r in rows
                )
                else "failed"
            )
        else:
            status = next(
                (
                    s
                    for s in ("running", "leased", "pending", "retry_wait", "paused")
                    if s in statuses
                ),
                "pending",
            )
    values = dict(
        status=status,
        completed_shards=sum(r["status"] == "completed" for r in rows),
        failed_shards=sum(r["status"] == "failed" for r in rows),
    )
    if status in TERMINAL:
        values["finished_at"] = now(conn)
    if status == "running" and task["started_at"] is None:
        values["started_at"] = now(conn)
    conn.execute(update(tasks).where(tasks.c.id == task_id).values(**values))


def register(conn, instance, host_id, producer_name, producer_version, capabilities, slots):
    conn.execute(select(func.pg_advisory_xact_lock(func.hashtext("agent:" + instance))))
    if (
        not slots
        or len(slots) > 2
        or len(set(slots)) != len(slots)
        or not set(capabilities) <= set(TYPES.values())
    ):
        raise CoreError("INVALID_PAYLOAD", "validation")
    old = (
        conn.execute(
            select(agents).where(agents.c.stable_instance_key == instance).with_for_update()
        )
        .mappings()
        .first()
    )
    if old:
        if old["host_id"] != host_id or old["producer_name"] != producer_name:
            raise CoreError("IDEMPOTENCY_CONFLICT")
        busy = conn.scalar(
            select(func.count())
            .select_from(shards)
            .where(shards.c.lease_owner == old["id"], shards.c.status.in_(ACTIVE))
        )
        if busy and (
            old["resource_slots_json"] != slots
            or old["capabilities"] != capabilities
            or old["producer_version"] != producer_version
        ):
            raise CoreError("RESOURCE_BUSY")
        conn.execute(
            update(agents)
            .where(agents.c.id == old["id"])
            .values(
                producer_version=producer_version,
                capabilities=capabilities,
                resource_slots_json=slots,
                heartbeat_at=now(conn),
            )
        )
        return old["id"]
    id = uuid4()
    conn.execute(
        insert(agents).values(
            id=id,
            stable_instance_key=instance,
            host_id=host_id,
            producer_name=producer_name,
            producer_version=producer_version,
            capabilities=capabilities,
            resource_slots_json=slots,
        )
    )
    return id


def lock_shard(conn, shard_id, *, monitor_control=False):
    task_id = conn.scalar(select(shards.c.task_id).where(shards.c.id == shard_id))
    if task_id is None:
        raise CoreError("INVALID_PAYLOAD", "validation")
    columns = None
    if monitor_control:
        # A 100k frozen intent is megabytes. Fencing needs control fields, while
        # non-monitor consumers (including comment completion) retain the intent.
        monitor = tasks.c.task_type.in_(("monitor_goods_run", "monitor_shops_run"))
        columns = tuple(
            case((monitor, None), else_=col).label(col.name)
            if col.name in ("request_json", "request_text") else col
            for col in tasks.c
        )
    task = row(conn, tasks, task_id, True, columns=columns)
    return task, row(conn, shards, shard_id, True)


def attempt(conn, shard):
    return dict(
        conn.execute(
            select(attempts).where(
                attempts.c.shard_id == shard["id"], attempts.c.sequence == shard["attempt_sequence"]
            )
        )
        .mappings()
        .one()
    )


def fence(conn, task, shard, agent_id, token, attempt_id=None):
    if task["status"] in ("paused", "cancelled") or shard["status"] not in ACTIVE:
        raise CoreError("TASK_NOT_WRITABLE")
    if shard["lease_owner"] != agent_id or not secrets.compare_digest(
        shard["lease_token"] or "", token
    ):
        raise CoreError("STALE_LEASE")
    if shard["lease_expires_at"] <= now(conn):
        raise CoreError("LEASE_EXPIRED")
    if attempt_id is not None and attempt(conn, shard)["id"] != attempt_id:
        raise CoreError("ATTRIBUTION_MISMATCH")


def clear_lease():
    return {
        "lease_owner": None,
        "lease_token": None,
        "lease_expires_at": None,
        "resource_key": None,
    }


def close_attempt(conn, shard, reason, error=None):
    a = attempt(conn, shard)
    at = min(now(conn), shard["lease_expires_at"]) if reason == "lease_expired" else now(conn)
    conn.execute(
        update(attempts)
        .where(attempts.c.id == a["id"])
        .values(
            finished_at=at,
            duration_ms=max(0, int((at - a["started_at"]).total_seconds() * 1000)),
            end_reason=reason,
            error=error or {},
            result_counts={
                "success": shard["success_count"],
                "failure": shard["failure_count"],
                "skip": shard["skip_count"],
            },
        )
    )


def reap(conn):
    due = list(
        conn.execute(
            select(shards.c.id, shards.c.task_id)
            .where(shards.c.status.in_(ACTIVE), shards.c.lease_expires_at <= func.clock_timestamp())
            .limit(32)
        )
    )
    for shard_id, task_id in due:
        task = (
            conn.execute(
                select(tasks).where(tasks.c.id == task_id).with_for_update(skip_locked=True)
            )
            .mappings()
            .first()
        )
        if not task:
            continue
        shard = row(conn, shards, shard_id, True)
        if shard["status"] not in ACTIVE or shard["lease_expires_at"] > now(conn):
            continue
        close_attempt(conn, shard, "lease_expired")
        recovery = shard["recovery_count"] + 1
        conn.execute(
            update(shards)
            .where(shards.c.id == shard_id)
            .values(
                **clear_lease(),
                status="retry_wait" if recovery <= 2 else "failed",
                recovery_count=recovery,
                available_at=now(conn),
            )
        )
        aggregate(conn, task_id)


def claim(conn, agent_id, capability, slot, ttl=60, task_types=None, task_id=None, monitor_fair=False):
    agent = row(conn, agents, agent_id, True)
    if capability not in agent["capabilities"] or slot not in agent["resource_slots_json"]:
        raise CoreError("INVALID_PAYLOAD", "validation")
    resource = digest([agent["host_id"], slot])
    conn.execute(select(func.pg_advisory_xact_lock(func.hashtext(resource))))
    reap(conn)
    if conn.scalar(
        select(func.count())
        .select_from(shards)
        .where(shards.c.resource_key == resource, shards.c.status.in_(ACTIVE))
    ):
        return None
    eligible = and_(
        shards.c.task_id == tasks.c.id,
        shards.c.status.in_(["pending", "retry_wait"]),
        shards.c.available_at <= func.clock_timestamp(),
        shards.c.capability_required == capability,
    )
    target = shards.c.payload_json["execution_target"]
    if task_id is None:
        # Legacy workers must not consume an explicitly owned activity's tasks.
        eligible = and_(eligible, target.astext.is_(None))
    else:
        eligible = and_(
            eligible,
            shards.c.task_id == task_id,
            or_(target.astext.is_(None), and_(
                target["device_id"].astext == slot,
                target["host_id"].astext == agent["host_id"],
            )),
        )
    if task_types is not None:
        if not task_types or any(t not in TYPES or TYPES[t] != capability for t in task_types):
            raise CoreError("INVALID_PAYLOAD", "validation")
        eligible = and_(eligible, shards.c.shard_type.in_(task_types))
    ordering = [tasks.c.created_at, tasks.c.id]
    if monitor_fair and capability == "web_monitor" and task_id is None:
        # Alternate daily and immediate work at shard boundaries. The last
        # attempt already persists our choice; no extra queue state is needed.
        previous = conn.execute(select(tasks.c.request_json).join(shards, shards.c.task_id == tasks.c.id).join(attempts, attempts.c.shard_id == shards.c.id).where(attempts.c.agent_id == agent_id, tasks.c.task_type.in_(["monitor_goods_run", "monitor_shops_run"])).order_by(attempts.c.started_at.desc(), attempts.c.id.desc()).limit(1)).scalar_one_or_none()
        prefer_manual = previous is None or previous.get("slot") is not None
        manual = tasks.c.request_json["slot"].astext.is_(None)
        ordering.insert(0, case((manual if prefer_manual else ~manual, 0), else_=1))
        if previous and previous.get('kind') in ('goods','shop'):
            # Within the preferred queue class, alternate product/shop slices as
            # well; an old large product task cannot postpone every shop for hours.
            ordering.insert(1,case((tasks.c.request_json['kind'].astext!=previous['kind'],0),else_=1))
    task = (
        conn.execute(
            select(tasks)
            .where(
                ~tasks.c.status.in_(["paused", "cancelled"]),
                select(shards.c.id).where(eligible).exists(),
            )
            .order_by(*ordering)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        .mappings()
        .first()
    )
    if not task:
        return None
    shard = dict(
        conn.execute(
            select(shards)
            .where(eligible, shards.c.task_id == task["id"])
            .order_by(shards.c.available_at, shards.c.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        .mappings()
        .one()
    )
    token = secrets.token_urlsafe(32)
    sequence = shard["attempt_sequence"] + 1
    attempt_id = uuid4()
    conn.execute(
        update(shards)
        .where(shards.c.id == shard["id"])
        .values(
            status="leased",
            lease_owner=agent_id,
            lease_token=token,
            lease_expires_at=now(conn) + timedelta(seconds=ttl),
            resource_key=resource,
            attempt_sequence=sequence,
        )
    )
    conn.execute(
        insert(attempts).values(
            id=attempt_id,
            shard_id=shard["id"],
            sequence=sequence,
            agent_id=agent_id,
            device_id=slot,
            producer_version=agent["producer_version"],
            lease_token_digest=digest(token),
            input_digest=digest(shard["payload_json"]),
            **({"started_at": now(conn)} if monitor_fair else {}),
        )
    )
    aggregate(conn, task["id"])
    leased = row(conn, shards, shard["id"])
    targets = leased["payload_json"].get("target_ids", [])
    confirmed = set(leased["checkpoint_json"].get("confirmed_ids", []))
    return dict(
        leased,
        attempt_id=attempt_id,
        device_id=slot,
        remaining_ids=[id for id in targets if id not in confirmed],
    )


def heartbeat(conn, agent_id, summary):
    allowed = {
        "pending_count",
        "pending_bytes",
        "blocked_count",
        "device_slots",
        "last_upload_at",
        "last_error_code",
        "checkpoint_revision",
    }
    if set(summary) - allowed:
        raise CoreError("INVALID_PAYLOAD", "validation")
    row(conn, agents, agent_id, True)
    conn.execute(
        update(agents)
        .where(agents.c.id == agent_id)
        .values(heartbeat_at=now(conn), runtime_summary_json=summary)
    )
    return {"status": "ok"}


def shard_action(conn, shard_id, agent_id, token, action, operation_key, payload=None):
    payload = payload or {}
    task, shard = lock_shard(conn, shard_id, monitor_control=True)
    a = attempt(conn, shard)
    action_digest = digest(
        {
            "action": action,
            "payload": payload,
            "agent_id": str(agent_id),
            "token_digest": digest(token),
        }
    )
    previous = a["actions_json"].get(operation_key)
    if previous:
        if previous["digest"] != action_digest:
            raise CoreError("IDEMPOTENCY_CONFLICT")
        return previous["response"]
    fence(conn, task, shard, agent_id, token)
    values = {}
    at = now(conn)
    if action == "start":
        if shard["status"] not in ("leased", "running"):
            raise CoreError("STATE_TRANSITION_INVALID")
        values["status"] = "running"
    elif action == "renew":
        values["lease_expires_at"] = at + timedelta(seconds=60)
    elif action == "checkpoint":
        if payload.get("expected_revision") != shard["checkpoint_revision"]:
            raise CoreError("CHECKPOINT_CONFLICT")
        values["checkpoint_revision"] = shard["checkpoint_revision"] + 1
        state = dict(shard["checkpoint_json"])
        state["handler_state"] = payload.get("handler_state", state.get("handler_state", {}))
        values["checkpoint_json"] = state
    elif action in ("complete", "fail"):
        if shard["status"] != "running":
            raise CoreError("STATE_TRANSITION_INVALID")
        if action == "complete":
            target = shard["payload_json"].get(
                "target", len(shard["payload_json"].get("target_ids", []))
            )
            values["status"] = (
                "completed"
                if shard["success_count"] >= target and not shard["failure_count"]
                else "partial_completed"
            )
            if target == 0 and shard["failure_count"]:
                values["status"] = "failed"
            if task["task_type"] == "collect_note_comments":
                from xhs_platform.mobile.comments.service import completion_status
                values["status"] = completion_status(conn, task, shard)
        else:
            error = payload.get("error", {})
            if not error.get("code") or not error.get("category"):
                raise CoreError("INVALID_PAYLOAD", "validation")
            error = Error.model_validate(
                dict(
                    message=error.get("message", error["code"]),
                    **{k: v for k, v in error.items() if k != "message"},
                )
            ).model_dump(mode="json")
            retries = shard["retry_count"] + 1
            values.update(last_error=error, retry_count=retries)
            if error["code"] == "CAPTURE_RATE_LIMITED":
                # One ordinary retry, on the original task/budget. A second hit requires AI.
                values.update(status="retry_wait" if retries == 1 else
                              ("partial_completed" if shard["success_count"] else "failed"),
                              available_at=at + timedelta(seconds=max(60, error.get("retry_after_seconds") or 60)))
            elif error["category"] == "risk":
                cold_recovery = (
                    task["task_type"].startswith("monitor_")
                    and error["code"] in ("MONITOR_ACCESS_BLOCKED", "MONITOR_SESSION_RESTRICTED")
                    and payload.get("monitor_http_461_recovery") is True
                    and type(payload.get("monitor_recovery_attempt")) is int
                    and payload["monitor_recovery_attempt"] >= 1
                )
                monitor_soft_risk = (
                    task["task_type"].startswith("monitor_")
                    and error["code"] in (
                        "MONITOR_ACCESS_BLOCKED",
                        "MONITOR_SESSION_RESTRICTED",
                        "RATE_LIMITED",
                        "MONITOR_RATE_LIMITED",
                    )
                )
                values["status"] = (
                    "retry_wait"
                    if cold_recovery or monitor_soft_risk or (
                        error["code"] in ("RATE_LIMITED", "MONITOR_RATE_LIMITED") and retries == 1
                    )
                    else "paused"
                )
                seconds = max(1, min(30, int(payload.get("monitor_retry_after_seconds") or 30))) if cold_recovery else 1800
                if task["task_type"].startswith("monitor_") and error["code"] in ("RATE_LIMITED", "MONITOR_RATE_LIMITED"):
                    seconds = max(1, min(86400, int(payload.get("monitor_retry_after_seconds") or 1800)))
                elif monitor_soft_risk and payload.get("monitor_retry_after_seconds"):
                    seconds = max(1, min(86400, int(payload.get("monitor_retry_after_seconds"))))
                values["available_at"] = at + timedelta(seconds=seconds)
            elif task["task_type"] == "monitor_shops_run" and error["code"] == "MONITOR_SHOP_SSR_EMPTY":
                # A verified empty SSR is missing data, never zero or a closed shop.
                # One delayed retry retains the original checkpoint and budget.
                values["status"] = "retry_wait" if retries == 1 else (
                    "partial_completed" if shard["success_count"] else "failed"
                )
                if retries == 1:
                    values["available_at"] = at + timedelta(seconds=600)
            elif error.get("retryable") and retries <= (
                2 if task["task_type"].startswith("collect_") else (1 if task["task_type"].startswith("monitor_") else 5)
            ):
                values.update(
                    status="retry_wait",
                    available_at=at + timedelta(seconds=min(60, 2 ** (retries - 1))),
                )
            else:
                values["status"] = "partial_completed" if shard["success_count"] else "failed"
        close_attempt(conn, shard, values["status"], payload.get("error"))
        values.update(clear_lease())
    else:
        raise CoreError("INVALID_PAYLOAD", "validation")
    context = payload.get("execution_context")
    history = dict(a["execution_context_history"])
    if context is not None:
        context = ExecutionContext.model_validate(context).model_dump(
            mode="json", exclude_none=True
        )
        if action not in ("start", "checkpoint") or not isinstance(context, dict):
            raise CoreError("INVALID_PAYLOAD", "validation")
        if context.get("device_id", a["device_id"]) != a["device_id"]:
            raise CoreError("ATTRIBUTION_MISMATCH")
        if context.get("keyword_id") is not None and context["keyword_id"] != shard[
            "payload_json"
        ].get("keyword_id"):
            raise CoreError("ATTRIBUTION_MISMATCH")
        if context.get("seller_id") is not None and context["seller_id"] != shard[
            "payload_json"
        ].get("seller_id"):
            raise CoreError("ATTRIBUTION_MISMATCH")
        existing = shard["execution_context_json"]
        if existing.get("generation", 0) > context.get("generation", 0):
            raise CoreError("CHECKPOINT_CONFLICT")
        bindings = list(history.get("bindings", []))
        if len(bindings) >= (1024 if task["task_type"] == "collect_note_comments" else 64):
            raise CoreError("OUTBOX_BACKPRESSURE", "technical")
        if bindings:
            bindings[-1] = dict(bindings[-1], ended_at=at.isoformat())
        bindings.append({"context": context, "started_at": at.isoformat()})
        history["bindings"] = bindings
        values["execution_context_json"] = context
    if action in ("start", "renew", "checkpoint"):
        history["valid_until"] = (
            values.get("lease_expires_at") or shard["lease_expires_at"]
        ).isoformat()
        conn.execute(
            update(attempts)
            .where(attempts.c.id == a["id"])
            .values(execution_context_history=history)
        )
    conn.execute(update(shards).where(shards.c.id == shard_id).values(**values, updated_at=at))
    aggregate(conn, task["id"])
    response = {
        "status": values.get("status", shard["status"]),
        "shard_id": str(shard_id),
        "checkpoint_revision": values.get("checkpoint_revision", shard["checkpoint_revision"]),
    }
    actions = dict(a["actions_json"])
    actions[operation_key] = {"digest": action_digest, "response": response}
    if len(actions) > (4096 if task["task_type"] == "collect_note_comments" else 1000):
        raise CoreError("OUTBOX_BACKPRESSURE", "technical")
    conn.execute(update(attempts).where(attempts.c.id == a["id"]).values(actions_json=actions))
    return response


def control(conn, task_id, action, human_cleared=False):
    task = row(conn, tasks, task_id, True)
    rows = list(
        conn.execute(
            select(shards)
            .where(shards.c.task_id == task_id)
            .order_by(shards.c.id)
            .with_for_update()
        ).mappings()
    )
    if task["status"] in ("completed", "cancelled"):
        if action == "cancel" and task["status"] == "cancelled":
            return {"status": "cancelled"}
        raise CoreError("STATE_TRANSITION_INVALID")
    if action in ("pause", "cancel"):
        status = "paused" if action == "pause" else "cancelled"
        for raw in rows:
            shard = dict(raw)
            if shard["status"] in TERMINAL:
                continue
            if shard["status"] in ACTIVE:
                close_attempt(conn, shard, status)
            conn.execute(
                update(shards)
                .where(shards.c.id == shard["id"])
                .values(status=status, **clear_lease())
            )
        conn.execute(
            update(tasks)
            .where(tasks.c.id == task_id)
            .values(status=status, control_version=task["control_version"] + 1)
        )
    elif action in ("resume", "retry-failed"):
        allowed = {"paused"} if action == "resume" else {"failed", "partial_completed"}
        changed = 0
        for shard in rows:
            if shard["status"] not in allowed:
                continue
            if shard["last_error"].get("category") == "risk" and not human_cleared:
                raise CoreError("TASK_NOT_WRITABLE", message="Explicit human clearance required")
            values = {"status": "pending", "available_at": now(conn)}
            if action == "retry-failed":
                values.update(retry_count=0, recovery_count=0)
                if task["task_type"] in ("collect_goods", "collect_notes") or (
                    task["task_type"] == "collect_shop_goods"
                    and shard["payload_json"].get("detail_policy") in ("identity_only", "list_only")
                ):
                    checkpoint = dict(shard["checkpoint_json"])
                    state = dict(checkpoint.get("handler_state", {}))
                    state["retry_authorization"] = {
                        "epoch": state.get("retry_authorization", {}).get("epoch", 0) + 1,
                        "authorized_at": now(conn).isoformat(),
                    }
                    checkpoint["handler_state"] = state
                    values.update(
                        checkpoint_json=checkpoint,
                        checkpoint_revision=shard["checkpoint_revision"] + 1,
                    )
            conn.execute(update(shards).where(shards.c.id == shard["id"]).values(**values))
            changed += 1
        if not changed:
            raise CoreError("STATE_TRANSITION_INVALID")
        conn.execute(
            update(tasks)
            .where(tasks.c.id == task_id)
            .values(status="pending", finished_at=None, control_version=task["control_version"] + 1)
        )
        aggregate(conn, task_id)
    else:
        raise CoreError("INVALID_PAYLOAD", "validation")
    audit(
        conn,
        "task_" + action,
        "Explicit task control",
        len(rows),
        target_type="task",
        target_ref=str(task_id),
    )
    return {"task_id": str(task_id), "status": row(conn, tasks, task_id)["status"]}


def task_info(conn, task_id):
    task = row(conn, tasks, task_id)
    rows = [
        dict(r) for r in conn.execute(select(shards).where(shards.c.task_id == task_id)).mappings()
    ]
    totals = {}
    for receipt in conn.execute(
        select(receipts.c.shard_id, receipts.c.response_json).where(receipts.c.task_id == task_id)
    ).mappings():
        counts = totals.setdefault(receipt["shard_id"], {"new_entities": 0, "new_hits": 0})
        for key in counts:
            counts[key] += receipt["response_json"].get(key, 0)
    for shard in rows:
        shard["ingest_totals"] = totals.get(shard["id"], {"new_entities": 0, "new_hits": 0})
        shard.pop("lease_token", None)
        if shard["attempt_sequence"]:
            a = attempt(conn, shard)
            a.pop("lease_token_digest", None)
            a.pop("actions_json", None)
            shard["latest_attempt"] = a
    result = dict(task, shards=rows)
    if task["task_type"] == "collect_note_comments":
        from xhs_platform.mobile.comments.service import summary
        result["comment_summary"] = summary(conn, task_id)
    return result

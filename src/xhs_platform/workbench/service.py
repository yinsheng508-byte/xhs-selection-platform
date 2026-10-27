"""Transactional quota and receipts over the existing monitoring task chain."""

from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import func, insert, select, update, and_, or_
from sqlalchemy.dialects.postgresql import insert as pg_insert

from xhs_platform.contracts.core import CoreError
from xhs_platform.db.catalog_schema import goods, shops
from xhs_platform.db.task_schema import tasks
from xhs_platform.monitoring.links import parse_link
from xhs_platform.monitoring.runs import create_manual, latest_slot
from xhs_platform.monitoring.targets import KEYS, SHANGHAI, TABLES, add_target

from .enrichment import cached
from .schema import accounts, submissions, watchlists


def quota(conn, account_id, at=None):
    at = at or conn.scalar(select(func.clock_timestamp()))
    day = at.astimezone(SHANGHAI).date()
    counts = dict(
        conn.execute(
            select(submissions.c.quota_state, func.count())
            .where(submissions.c.account_id == account_id, submissions.c.quota_day == day)
            .group_by(submissions.c.quota_state)
        ).all()
    )
    used, reserved = counts.get("used", 0), counts.get("reserved", 0)
    return {
        "day": day.isoformat(),
        "limit": 10,
        "used": used,
        "reserved": reserved,
        "remaining": max(0, 10 - used - reserved),
        "resets_at": datetime.combine(day + timedelta(days=1), datetime.min.time(), SHANGHAI),
    }


def queue_target(conn, kind, platform_id, at=None):
    at = at or conn.scalar(select(func.clock_timestamp()))
    slot = latest_slot(at)
    return create_manual(
        conn,
        kind=kind,
        idempotency_key=f"workbench:{slot.isoformat()}:{platform_id}",
        target_ids=[platform_id],
    )


def ensure_initial(conn, kind, platform_id, at):
    """Reuse in-flight work; one explicit same-day repair, never a new retry loop."""
    if cached(conn, kind, platform_id, at):
        return None
    from xhs_platform.monitoring.runs import TASK_TYPES
    running = conn.scalar(select(tasks.c.id).where(
        tasks.c.task_type == TASK_TYPES[kind],
        tasks.c.status.not_in(("completed", "partial_completed", "failed", "cancelled")),
        tasks.c.request_json["target_ids"].contains([platform_id])).order_by(tasks.c.created_at).limit(1))
    if running:
        return running
    planned = queue_target(conn, kind, platform_id, at)
    task_id = planned["task_id"]
    if task_id and conn.scalar(select(tasks.c.status).where(tasks.c.id == task_id)) in (
        "completed", "partial_completed", "failed", "cancelled"
    ):
        task_id = create_manual(conn, kind=kind,
            idempotency_key=f"workbench-repair:{latest_slot(at).isoformat()}:{platform_id}",
            target_ids=[platform_id])["task_id"]
    return task_id


def submit(conn, account, link, idempotency_key, *, known_seller=None):
    target = parse_link(link)
    conn.execute(select(func.pg_advisory_xact_lock(func.hashtext("monitor-enrollment"))))
    # Stable lock order: user -> object. Concurrent requests cannot exceed the day quota.
    conn.execute(
        select(accounts.c.id).where(accounts.c.id == account["id"]).with_for_update()
    ).one()
    old = (
        conn.execute(
            select(submissions).where(
                submissions.c.account_id == account["id"],
                submissions.c.idempotency_key == idempotency_key,
            )
        )
        .mappings()
        .first()
    )
    if old:
        if old["target_type"] != target.kind or old["platform_id"] != target.platform_id:
            raise CoreError("IDEMPOTENCY_CONFLICT", "conflict")
        return receipt(conn, old)
    conn.execute(
        select(
            func.pg_advisory_xact_lock(
                func.hashtext(f"workbench:{target.kind}:{target.platform_id}")
            )
        )
    )
    table, key = TABLES[target.kind], KEYS[target.kind]
    existing = (
        conn.execute(select(table).where(table.c[key] == target.platform_id)).mappings().first()
    )
    if existing and existing["status"] != "active":
        raise CoreError(
            "MONITOR_MANAGED_BY_OPERATOR", "conflict", message="该对象已暂停或移除，请联系运营"
        )
    at = conn.scalar(select(func.clock_timestamp()))
    free = existing is not None or account["role"] == "operator"
    if not free and quota(conn, account["id"], at)["remaining"] < 1:
        raise CoreError("DAILY_QUOTA_EXCEEDED", "validation", message="今日10个添加额度已用完")
    task_id = None
    if existing is not None:
        task_id = ensure_initial(conn, target.kind, target.platform_id, at)
    if existing is None:
        add_target(
            conn,
            target.kind,
            target.platform_id,
            add_source="user_specified",
            include_shop=target.kind == "goods",
            canonical_url=target.canonical_url,
        )
        if target.kind == "goods":
            from xhs_platform.monitoring.covers import queue_cover

            queue_cover(conn, target.platform_id)
        # The first run is immediate; ongoing runs use the next configured daily slot.
        conn.execute(
            update(table)
            .where(table.c[key] == target.platform_id)
            .values(next_scheduled_slot=latest_slot(at) + timedelta(days=1))
        )
        task_id = queue_target(conn, target.kind, target.platform_id, at)["task_id"]
    if target.kind == "goods":
        # Reuse a seller identity already in the read-only public cohort. This
        # creates membership/tasks, never an invented sales observation.
        if (
            known_seller
            and conn.scalar(select(goods.c.seller_id).where(goods.c.goods_id == target.platform_id))
            is None
        ):
            from xhs_platform.catalog.store import entity

            entity(conn, "shop", known_seller, at)
            conn.execute(
                update(goods)
                .where(goods.c.goods_id == target.platform_id, goods.c.seller_id.is_(None))
                .values(seller_id=known_seller)
            )
        if existing:
            add_target(
                conn, "goods", target.platform_id, add_source="user_specified", include_shop=True
            )
        from xhs_platform.monitoring.enrollment import associate_shop
        associate_shop(conn,target.platform_id,at=at)
    conn.execute(
        pg_insert(watchlists)
        .values(
            account_id=account["id"],
            target_type=target.kind,
            platform_id=target.platform_id,
            private_only=False,
        )
        .on_conflict_do_nothing()
    )
    from .catalog_access import share
    share(conn, target.kind, target.platform_id, reason="user submission")
    record = {
        "id": uuid4(),
        "account_id": account["id"],
        "idempotency_key": idempotency_key,
        "target_type": target.kind,
        "platform_id": target.platform_id,
        "canonical_url": target.canonical_url,
        "quota_day": at.astimezone(SHANGHAI).date(),
        "quota_state": "free" if free else "reserved",
        "status": "duplicate" if existing else "pending",
        "task_id": task_id,
    }
    conn.execute(insert(submissions).values(**record))
    return receipt(conn, record)


def receipt(conn, row):
    row = dict(row)
    # Only safe fields; accounts/other users' receipt IDs are never projected.
    kind, platform_id = row["target_type"], row["platform_id"]
    target = (
        conn.execute(select(TABLES[kind]).where(TABLES[kind].c[KEYS[kind]] == platform_id))
        .mappings()
        .first()
    )
    seller_id = (
        platform_id
        if kind == "shop"
        else conn.scalar(select(goods.c.seller_id).where(goods.c.goods_id == platform_id))
    )
    shop = (
        conn.execute(select(TABLES["shop"]).where(TABLES["shop"].c.seller_id == seller_id))
        .mappings()
        .first()
        if seller_id
        else None
    )

    def state(t, object_kind, object_id):
        if not t:
            return {"status": "seller_unknown" if not object_id else "not_monitored", "observed_at": None, "error_code": None}
        if t['status']!='active':
            return {'status':t['status'],'observed_at':t['last_success_at'],'error_code':t['last_failure_code']}
        ready = t["baseline_ready"]
        if ready and row["status"] in ("pending", "partial"):
            ready = cached(conn, object_kind, object_id)
        return {
            "status": "ready" if ready else "failed" if t["last_failure_code"] else "pending",
            "observed_at": t["last_success_at"],
            "error_code": t["last_failure_code"],
        }

    from .schema import catalog_visibility
    hidden = conn.scalar(select(catalog_visibility.c.status).where(
        catalog_visibility.c.target_type == kind,
        catalog_visibility.c.platform_id == platform_id)) == "withdrawn"
    from xhs_platform.monitoring.observations import TABLES as OBS
    obs = OBS[kind]
    sample = conn.execute(select(obs).where(obs.c[KEYS[kind]] == platform_id,
        obs.c.origin == "native_monitor", obs.c.fetch_status.in_(("success", "partial_success")),
        obs.c.sales_value.is_not(None)).order_by(obs.c.producer_observed_at.desc(), obs.c.id.desc()).limit(1)).mappings().first() if not hidden else None
    initial = None if hidden else {"platform_id": platform_id, "target_type": kind,
        "sales_value": str(sample["sales_value"]) if sample else None,
        "sales_precision": sample["sales_precision"] if sample else "missing",
        "observed_at": sample["producer_observed_at"] if sample else None,
        "observation_id": str(sample["id"]) if sample else None}
    from xhs_platform.monitoring.schema import growth_metrics
    from xhs_platform.monitoring.versions import active_version
    from xhs_platform.display.schema import datasets,items
    version=active_version()
    metric=conn.execute(select(growth_metrics).where(growth_metrics.c.target_type==kind,
        growth_metrics.c.target_platform_id==platform_id,growth_metrics.c.current_observation_id==sample['id'],
        growth_metrics.c.calculation_version==version)).mappings().first() if sample else None
    published=conn.execute(select(items.c.current_observation_id,datasets.c.id,datasets.c.calculation_version).join(datasets,items.c.dataset_id==datasets.c.id)
        .where(datasets.c.state=='published',items.c.target_type==kind,items.c.platform_id==platform_id)).mappings().first() if not hidden else None
    calculation={'status':'calculated' if metric and metric['estimated_24h_growth'] is not None else
        'accumulating' if metric else 'pending' if sample else 'awaiting_sample',
        'reason':metric['ineligible_reason'] if metric else None,'policy_version':version}
    return {
        "id": str(row["id"]),
        "target_type": kind,
        "platform_id": platform_id,
        "name": None if hidden else (conn.scalar(select(goods.c.title).where(goods.c.goods_id == platform_id))
        if kind == "goods"
        else conn.scalar(select(shops.c.name).where(shops.c.seller_id == platform_id))),
        "seller_id": seller_id,
        "canonical_url": row["canonical_url"],
        "status": row["status"],
        "quota_state": row["quota_state"],
        "quota_day": str(row["quota_day"]),
        "goods": state(target, "goods", platform_id) if kind == "goods" else None,
        "shop": state(shop, "shop", seller_id),
        "error_code": row.get("error_code"),
        "created_at": row.get("created_at"),
        "result_stage": "initial",
        "dataset_id": None,
        "state_as_of": conn.scalar(select(func.clock_timestamp())),
        "initial_item": initial,
        "visibility_state": "withdrawn" if hidden else "shared",
        "collection": {"status": conn.scalar(select(tasks.c.status).where(tasks.c.id == row["task_id"])) if row.get("task_id") else "reused" if sample else "pending"},
        "calculation":None if hidden else calculation,
        "publication":{'status':'withdrawn' if hidden else 'published' if published and sample
            and published['current_observation_id']==sample['id'] and published['calculation_version']==version
            else 'pending_edition' if sample else 'awaiting_sample',
            'dataset_id':str(published['id']) if published else None},
    }


def own_submissions(conn, account_id, *, limit=50, cursor=None, stage="all", dataset_id=None, kind=None):
    import base64, json
    from uuid import UUID
    query = select(submissions).where(submissions.c.account_id == account_id)
    if kind is not None:
        if kind not in ('goods','shop'):raise CoreError('INVALID_FILTER','validation')
        query = query.where(submissions.c.target_type == kind)
    scope = [str(account_id), stage, dataset_id] + ([kind] if kind else [])
    if stage == "pending":
        latest = select(submissions.c.id).where(submissions.c.account_id == account_id).distinct(
            submissions.c.target_type, submissions.c.platform_id).order_by(
            submissions.c.target_type, submissions.c.platform_id, submissions.c.created_at.desc(), submissions.c.id.desc())
        query = query.where(submissions.c.id.in_(latest), submissions.c.status != "failed")
        if dataset_id:
            from xhs_platform.display.schema import items as display_items
            query = query.where(~select(display_items.c.platform_id).where(
                display_items.c.dataset_id == UUID(dataset_id),
                display_items.c.target_type == submissions.c.target_type,
                display_items.c.platform_id == submissions.c.platform_id).exists())
        else:
            query = query.where(submissions.c.status.in_(("pending", "partial")))
    if cursor:
        try:
            raw = json.loads(base64.urlsafe_b64decode(cursor))
            if raw[0] != scope:raise ValueError
            at, id_ = datetime.fromisoformat(raw[1]), UUID(raw[2])
        except (ValueError, TypeError, KeyError, IndexError):
            raise CoreError("INVALID_CURSOR", "validation") from None
        query = query.where(or_(submissions.c.created_at < at, and_(submissions.c.created_at == at, submissions.c.id < id_)))
    rows = list(conn.execute(query.order_by(submissions.c.created_at.desc(), submissions.c.id.desc()).limit(limit+1)).mappings())
    next_cursor = None
    if len(rows) > limit:
        row = rows[limit-1]
        next_cursor = base64.urlsafe_b64encode(json.dumps([scope,row["created_at"].isoformat(),str(row["id"])]).encode()).decode()
    return {"items": [receipt(conn, r) for r in rows[:limit]], "next_cursor": next_cursor}


def reconcile(conn, *, plan_missing=True):
    """Recover receipts after worker/process failure; never edits source observations."""
    rows = list(
        conn.execute(
            select(submissions)
            .where(submissions.c.status.in_(("pending", "partial")))
            .order_by(submissions.c.updated_at, submissions.c.id)
            .limit(100)
            .with_for_update(skip_locked=True)
        ).mappings()
    )
    for row in rows:
        kind, pid = row["target_type"], row["platform_id"]
        target = (
            conn.execute(select(TABLES[kind]).where(TABLES[kind].c[KEYS[kind]] == pid))
            .mappings()
            .one()
        )
        ready = target["baseline_ready"]
        task_status = (
            conn.scalar(select(tasks.c.status).where(tasks.c.id == row["task_id"]))
            if row["task_id"]
            else None
        )
        quota_state, status = row["quota_state"], row["status"]
        seller_id = (
            pid
            if kind == "shop"
            else conn.scalar(select(goods.c.seller_id).where(goods.c.goods_id == pid))
        )
        if ready:
            quota_state = "used" if quota_state == "reserved" else quota_state
            if kind == "goods":
                shop = (
                    conn.execute(
                        select(TABLES["shop"]).where(TABLES["shop"].c.seller_id == seller_id)
                    )
                    .mappings()
                    .first()
                    if seller_id
                    else None
                )
                shop_ready = bool(shop and cached(conn, "shop", seller_id))
                if plan_missing and shop and shop["status"] == "active" and not shop_ready:
                    queue_target(conn, "shop", seller_id)
                status = "completed" if shop_ready else "partial"
            else:
                status = "completed"
        elif task_status in ("failed", "cancelled", "completed", "partial_completed"):
            quota_state = "released" if quota_state == "reserved" else quota_state
            status = "failed"
        conn.execute(
            update(submissions)
            .where(submissions.c.id == row["id"])
            .values(
                status=status,
                quota_state=quota_state,
                seller_id=seller_id,
                error_code=target["last_failure_code"] if status == "failed" else None,
                updated_at=func.clock_timestamp(),
            )
        )

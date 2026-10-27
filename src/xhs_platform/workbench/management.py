"""Operator enrollment over the existing independent targets and C2 queue."""

import hashlib

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from xhs_platform.catalog.store import audit
from xhs_platform.db.catalog_schema import goods, shops
from xhs_platform.monitoring.covers import queue_cover
from xhs_platform.monitoring.runs import create_manual, latest_slot
from xhs_platform.monitoring.targets import KEYS, TABLES, control_target, next_slot
from xhs_platform.workbench import imports
from xhs_platform.workbench.schema import watchlists


def enroll(conn, account, kind, ids, batch_id, request_id):
    conn.execute(__import__("sqlalchemy").text("SET LOCAL statement_timeout = 120000"))
    conn.execute(select(func.pg_advisory_xact_lock(func.hashtext("monitor-enrollment"))))
    catalog, key = (goods if kind == "goods" else shops), KEYS[kind]
    query = select(catalog.c[key]).where(catalog.c.deleted_at.is_(None))
    if batch_id:
        query = query.where(catalog.c[key].in_(imports.file_members(kind, batch_id)))
    else:
        query = query.where(catalog.c[key].in_(ids), catalog.c[key].in_(imports.file_members(kind)))
    accepted = sorted(set(conn.scalars(query)))
    at = conn.scalar(select(func.clock_timestamp()))
    counts = {"added": 0, "already_active": 0, "skipped": [], "shops_added": 0}

    def add_many(target_kind, candidates, parent=None):
        table, target_key = TABLES[target_kind], KEYS[target_kind]
        if not candidates:
            return []
        new = set()
        for start in range(0, len(candidates), 500):
            group = candidates[start : start + 500]
            values = [
                {
                    target_key: pid,
                    "add_source": "goods_shop" if parent else "user_specified",
                    "add_reason": "运营手动加入",
                    "source_goods_id": parent.get(pid) if parent else None,
                    "include_shop": target_kind == "goods",
                    "next_scheduled_slot": next_slot(at),
                }
                for pid in group
            ]
            new.update(
                conn.scalars(
                    insert(table)
                    .values(values)
                    .on_conflict_do_nothing(index_elements=[target_key])
                    .returning(table.c[target_key])
                )
            )
        states = dict(
            conn.execute(
                select(table.c[target_key], table.c.status).where(
                    table.c[target_key].in_(candidates)
                )
            ).all()
        )
        active = [pid for pid in candidates if states[pid] == "active"]
        from .catalog_access import share
        for pid in active:
            share(conn, target_kind, pid, reason="operator enrollment")
        counts["skipped"].extend(
            {"kind": target_kind, "platform_id": pid, "status": states[pid]}
            for pid in candidates
            if states[pid] != "active"
        )
        if target_kind == kind:
            counts["added"] += len(new)
            counts["already_active"] += len(active) - len(new)
        else:
            counts["shops_added"] += len(new)
        for start in range(0, len(active), 500):
            conn.execute(
                insert(watchlists)
                .values(
                    [
                        {
                            "account_id": account["id"],
                            "target_type": target_kind,
                            "platform_id": pid,
                            "private_only": False,
                        }
                        for pid in active[start : start + 500]
                    ]
                )
                .on_conflict_do_nothing()
            )
        if target_kind == "goods":
            from xhs_platform.monitoring.schema import goods_images

            conn.execute(
                update(table).where(table.c.goods_id.in_(active)).values(include_shop=True)
            )
            for start in range(0, len(active), 500):
                conn.execute(
                    insert(goods_images)
                    .values(
                        [
                            {
                                "goods_id": pid,
                                "image_kind": "monitor_cover",
                                "download_status": "pending",
                            }
                            for pid in active[start : start + 500]
                        ]
                    )
                    .on_conflict_do_nothing(index_elements=["goods_id", "image_kind"])
                )
        return active

    active = add_many(kind, accepted)
    plans = []
    from xhs_platform.monitoring.runs import needs_initial
    needed = needs_initial(conn, kind, active, at)
    if needed:
        plans.append(
            create_manual(
                conn,
                kind=kind,
                idempotency_key="operator:"
                + latest_slot(at).isoformat()
                + ":"
                + hashlib.sha256("\n".join(needed).encode()).hexdigest()[:24],
                target_ids=needed,
            )
        )
    if kind == "goods" and active:
        parents = {}
        for pid, seller in conn.execute(
            select(goods.c.goods_id, goods.c.seller_id).where(
                goods.c.goods_id.in_(active), goods.c.seller_id.is_not(None)
            )
        ):
            parents.setdefault(seller, pid)
        shop_ids = add_many("shop", sorted(parents), parents)
        shop_ids = needs_initial(conn, "shop", shop_ids, at)
        if shop_ids:
            plans.append(
                create_manual(
                    conn,
                    kind="shop",
                    idempotency_key="operator:"
                    + latest_slot(at).isoformat()
                    + ":"
                    + hashlib.sha256("\n".join(shop_ids).encode()).hexdigest()[:24],
                    target_ids=shop_ids,
                )
            )
    audit(
        conn,
        "operator_monitor_enroll",
        "Operator explicitly enrolled uploaded catalog",
        counts["added"] + counts["shops_added"],
        target_type=kind,
        target_ref=request_id,
    )
    return {**counts, "selected": len(accepted), "plans": plans}


def control(conn, kind, pid, action):
    table, key = TABLES[kind], KEYS[kind]
    previous = conn.scalar(
        select(table.c.status).where(table.c[key] == pid).with_for_update()
    )
    if action == "resume" and previous == "active":
        return {"kind": kind, "platform_id": pid, "status": "active"}
    result = control_target(conn, kind, pid, action)
    if action == "remove":
        from .catalog_access import withdraw
        withdraw(conn, kind, pid)
    if action == "resume":
        from .schema import catalog_visibility
        # Only restore a previously shared object explicitly withdrawn by remove.
        conn.execute(update(catalog_visibility).where(catalog_visibility.c.target_type==kind,
            catalog_visibility.c.platform_id==pid,catalog_visibility.c.status=='withdrawn',
            catalog_visibility.c.reason!='operator remove private').values(
                status='shared',reason='operator resumed',updated_at=func.clock_timestamp()))
        if kind == "goods":
            queue_cover(conn, pid)
        # The previous immediate task may already have ended while paused.
        # Each explicit lifecycle transition needs its own task identity.
        resumed_at = conn.scalar(select(table.c.updated_at).where(table.c[key] == pid))
        create_manual(
            conn,
            kind=kind,
            idempotency_key=f"operator-resume:{pid}:{resumed_at.isoformat()}",
            target_ids=[pid],
        )
    return result

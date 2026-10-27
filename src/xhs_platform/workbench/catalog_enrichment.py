"""Fixed known-ID enrollment and optional execution through the original C2 worker.

Source catalog connections are read-only. Old state.json/results are never rewritten.
"""

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path

from sqlalchemy import any_, cast, create_engine, func, select, text, update
from sqlalchemy.dialects.postgresql import ARRAY

from xhs_platform.catalog.store import entity
from xhs_platform.core.config import load_settings
from xhs_platform.db.catalog_schema import goods
from xhs_platform.db.task_schema import tasks
from xhs_platform.monitoring.covers import queue_cover
from xhs_platform.monitoring.runs import create_manual
from xhs_platform.monitoring.schema import (
    goods_images,
    goods_monitor_observations,
    shop_monitor_observations,
)
from xhs_platform.monitoring.targets import add_target


def save(path, value):
    """Small private CLI receipt, not an independent task checkpoint."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    fd = os.open(temp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as out:
        json.dump(value, out, ensure_ascii=False, default=str)
    os.replace(temp, path)


async def anonymous_request(request):
    request.headers.pop("cookie", None)
    request.headers.pop("authorization", None)


def enroll(conn, ids, *, batch, known_sellers=None):
    """Only an explicit cohort becomes public monitoring; no student/quota impersonation."""
    ids = list(dict.fromkeys(ids))
    if not ids:
        raise ValueError("Explicit known IDs required")
    at = conn.scalar(select(func.clock_timestamp()))
    for pid in ids:
        add_target(conn, "goods", pid, add_source="server_catalog", include_shop=True)
        queue_cover(conn, pid)
        seller = (known_sellers or {}).get(pid)
        if seller:
            entity(conn, "shop", seller, at)
            conn.execute(
                update(goods)
                .where(goods.c.goods_id == pid, goods.c.seller_id.is_(None))
                .values(seller_id=seller)
            )
            add_target(conn, "shop", seller, add_source="server_catalog", source_goods_id=pid)
        from xhs_platform.monitoring.enrollment import associate_shop
        associate_shop(conn,pid,at=at)
    return create_manual(conn, kind="goods", idempotency_key="catalog:" + batch, target_ids=ids)


def manifest_ids(manifest):
    ids = [r["goods_id"] for r in manifest["selected"]]
    if not ids or len(ids) != len(set(ids)) or len(ids) != manifest["selected_count"]:
        raise ValueError("Invalid fixed product cohort")
    return ids


def source_members(source, manifest):
    ids = manifest_ids(manifest)
    with source.connect() as conn, conn.begin():
        conn.execute(text("SET TRANSACTION READ ONLY"))
        if conn.scalar(text("select current_database()")) != manifest["source_database"]:
            raise ValueError("Source database identity mismatch")
        rows = dict(
            conn.execute(
                select(goods.c.goods_id, goods.c.seller_id).where(
                    goods.c.goods_id == any_(cast(ids, ARRAY(goods.c.goods_id.type)))
                )
            ).all()
        )
        if set(rows) != set(ids):
            raise ValueError("Source cohort contains unknown IDs")
        if manifest.get("category_id"):
            from xhs_platform.categories.schema import goods_categories

            members = set(
                conn.scalars(
                    select(goods_categories.c.goods_id).where(
                        goods_categories.c.category_id == manifest["category_id"]
                    )
                )
            )
            if members != set(ids):
                raise ValueError("Category membership differs from the frozen cohort")
        return rows


def cohort_receipt(conn, ids, planned, shop_plan=None):
    goods_status = (
        conn.scalar(select(tasks.c.status).where(tasks.c.id == planned["task_id"]))
        if planned["task_id"]
        else "not_planned"
    )
    sellers = list(
        conn.scalars(
            select(goods.c.seller_id)
            .where(
                goods.c.goods_id == any_(cast(ids, ARRAY(goods.c.goods_id.type))),
                goods.c.seller_id.is_not(None),
            )
            .distinct()
        )
    )
    shops_status = (
        conn.scalar(select(tasks.c.status).where(tasks.c.id == shop_plan["task_id"]))
        if shop_plan and shop_plan["task_id"]
        else "not_planned"
    )
    goods_success = conn.scalar(
        select(func.count(func.distinct(goods_monitor_observations.c.goods_id))).where(
            goods_monitor_observations.c.task_id == planned["task_id"],
            goods_monitor_observations.c.fetch_status.in_(("success", "partial_success")),
        )
    )
    shop_success = (
        conn.scalar(
            select(func.count(func.distinct(shop_monitor_observations.c.seller_id))).where(
                shop_monitor_observations.c.seller_id
                == any_(cast(sellers, ARRAY(shop_monitor_observations.c.seller_id.type))),
                shop_monitor_observations.c.task_id == shop_plan["task_id"],
                shop_monitor_observations.c.fetch_status.in_(("success", "partial_success")),
            )
        )
        if sellers and shop_plan and shop_plan["task_id"]
        else 0
    )
    covers = dict(
        conn.execute(
            select(goods_images.c.download_status, func.count())
            .where(goods_images.c.goods_id == any_(cast(ids, ARRAY(goods_images.c.goods_id.type))))
            .group_by(goods_images.c.download_status)
        ).all()
    )
    missing_seller = conn.scalar(
        select(func.count())
        .select_from(goods)
        .where(
            goods.c.goods_id == any_(cast(ids, ARRAY(goods.c.goods_id.type))),
            goods.c.seller_id.is_(None),
        )
    )
    complete = (
        goods_success == len(ids)
        and missing_seller == 0
        and len(sellers) > 0
        and shop_success == len(sellers)
        and covers.get("saved", 0) == len(ids)
    )
    return {
        "task_id": str(planned["task_id"]),
        "planned": len(ids),
        "status": "completed" if complete else "incomplete",
        "goods": {
            "task_status": goods_status,
            "success_observations": goods_success,
            "expected": len(ids),
        },
        "shops": {
            "task_id": str(shop_plan["task_id"]) if shop_plan else None,
            "task_status": shops_status,
            "known_sellers": len(sellers),
            "success_observations": shop_success,
            "goods_missing_seller": missing_seller,
        },
        "covers": {"expected": len(ids), "states": covers},
    }


async def run(args, *, client=None):
    from xhs_platform.monitoring.access_state import AccessState
    from xhs_platform.monitoring.identities import IdentityPool
    from xhs_platform.monitoring.worker import AccessGate, run_once

    raw = Path(args.manifest).read_bytes()
    manifest = json.loads(raw)
    batch = hashlib.sha256(raw).hexdigest()
    ids = manifest_ids(manifest)
    settings = (
        load_settings(env_file=Path(args.env_file))
        if getattr(args, "env_file", None)
        else load_settings()
    )
    if getattr(args, "max_shards", 10000) < 1:
        raise ValueError("max_shards must be positive")
    from xhs_platform.monitoring.fetchers.http import BROWSER_HEADERS, browser_headers

    BROWSER_HEADERS.update(browser_headers(settings.monitor_ua_platform))
    os.environ["XHS_MONITOR_BROWSER_FALLBACK"] = str(settings.monitor_browser_fallback).lower()
    if settings.monitor_http_proxy:
        os.environ["HTTPS_PROXY"] = settings.monitor_http_proxy.get_secret_value()
    shop_plan = None
    if settings.workbench_catalog_database_url is None and settings.workbench_database_mode != "single":
        raise ValueError("An explicit read-only catalog source is required")
    # Source and destination have separate, explicit roles; source never migrates/writes.
    source = create_engine(
        settings.database_url.get_secret_value() if settings.workbench_database_mode == "single" else settings.workbench_catalog_database_url.get_secret_value(),
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=10000"},
    )
    target = create_engine(settings.database_url.get_secret_value())
    owned = None
    access_state = AccessState(settings.monitor_access_state)
    try:
        with target.connect() as conn:
            actual = conn.scalar(text("select current_database()"))
            if (
                actual != settings.expected_database
                or actual.startswith("xhs_ppt_products_10000_r2_")
                or actual == manifest["source_database"] and settings.workbench_database_mode != "single"
            ):
                raise ValueError("An isolated writable monitoring target is required")
        sellers = source_members(source, manifest)
        with target.begin() as conn:
            planned = enroll(conn, ids, batch=batch, known_sellers=sellers)
        if getattr(args, "execute", False) and planned["task_id"] is not None:
            if client is None and settings.monitor_identity_enabled:
                owned = IdentityPool(
                    settings.monitor_identity_store,
                    size=settings.monitor_identity_count,
                    refresh_seconds=settings.monitor_identity_refresh_seconds,
                    proxy=settings.monitor_http_proxy.get_secret_value()
                    if settings.monitor_http_proxy
                    else None,
                    timeout=settings.monitor_browser_timeout,
                    channel=settings.monitor_browser_channel,
                )
                client = owned
            for _ in range(getattr(args, "max_shards", 10000)):
                result = await run_once(
                    target,
                    access_state=access_state,
                    task_id=planned["task_id"],
                    client=client,
                    data_root=Path(args.data_root),
                    gate=AccessGate(
                        target,
                        max_inflight=settings.monitor_concurrency,
                        hourly_limit=settings.monitor_hourly_limit,
                        round_limit=settings.monitor_round_limit,
                        jitter=settings.monitor_jitter_range,
                        daily_limit=settings.monitor_daily_limit,
                    ),
                )
                if result["status"] in (
                    "idle",
                    "another_worker_active",
                    "budget_exhausted",
                    "retry_wait",
                    "paused",
                    "access_paused",
                    "cooldown",
                ) or result.get("requires_attention"):
                    break
            with target.begin() as conn:
                seller_ids = list(
                    conn.scalars(
                        select(goods.c.seller_id)
                        .where(
                            goods.c.goods_id == any_(cast(ids, ARRAY(goods.c.goods_id.type))),
                            goods.c.seller_id.is_not(None),
                        )
                        .distinct()
                    )
                )
                for seller in seller_ids:
                    add_target(conn, "shop", seller, add_source="server_catalog")
                shop_plan = (
                    create_manual(
                        conn,
                        kind="shop",
                        idempotency_key="catalog:" + batch + ":shops",
                        target_ids=seller_ids,
                    )
                    if seller_ids
                    else None
                )
            if shop_plan:
                for _ in range(getattr(args, "max_shards", 10000)):
                    result = await run_once(
                        target,
                        access_state=access_state,
                        task_id=shop_plan["task_id"],
                        client=client,
                        data_root=Path(args.data_root),
                        gate=AccessGate(
                            target,
                            max_inflight=settings.monitor_concurrency,
                            hourly_limit=settings.monitor_hourly_limit,
                            round_limit=settings.monitor_round_limit,
                            jitter=settings.monitor_jitter_range,
                            daily_limit=settings.monitor_daily_limit,
                        ),
                    )
                    if result["status"] in (
                        "idle",
                        "another_worker_active",
                        "budget_exhausted",
                        "retry_wait",
                        "paused",
                        "access_paused",
                        "cooldown",
                    ) or result.get("requires_attention"):
                        break
        with target.connect() as conn:
            receipt = cohort_receipt(conn, ids, planned, shop_plan)
        receipt.update(manifest_sha256=batch, source_read_only=True)
        save(Path(args.state_dir) / "c2-receipt.json", receipt)
        return receipt
    finally:
        if owned:
            await owned.aclose()
        source.dispose()
        target.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True)
    parser.add_argument(
        "--env-file", help="Optional dotenv override; otherwise use process environment"
    )
    parser.add_argument("--state-dir", required=True)
    parser.add_argument("--data-root", default="data")
    parser.add_argument(
        "--execute", action="store_true", help="Run the cohort using C2; default only enrolls"
    )
    parser.add_argument("--max-shards", type=int, default=10000)
    args = parser.parse_args()
    print(json.dumps(asyncio.run(run(args)), default=str))


if __name__ == "__main__":
    main()

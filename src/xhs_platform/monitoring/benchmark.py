"""Local isolated PG capacity/protocol check. Never contacts the platform."""

import argparse
import asyncio
import json
import time
from pathlib import Path
from uuid import uuid4

import httpx
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.dialects.postgresql import insert

from xhs_platform.core.config import load_settings
from xhs_platform.db.catalog_schema import goods
from xhs_platform.monitoring.runs import create_due, create_manual, latest_slot
from xhs_platform.monitoring.schema import (
    goods_monitor_observations,
    goods_monitor_targets,
    monitor_access_budget,
)
from xhs_platform.monitoring.status import write_status
from xhs_platform.monitoring.worker import AccessGate, run_once


async def benchmark(engine, *, count, execute_limit, output):
    if not 1 <= count <= 100000 or not 0 <= execute_limit <= count:
        raise ValueError("Count requires 1..100000; execute_limit requires 0..count")
    with engine.connect() as c:
        actual = c.scalar(text("select current_database()"))
        if not actual.endswith("_test"):
            raise ValueError("An isolated _test database is required; no production writes")
    prefix = "scale-" + uuid4().hex[:10] + "-"
    ids = [prefix + str(i) for i in range(count)]
    started = time.monotonic()
    with engine.begin() as c:
        slot = latest_slot(c.scalar(select(func.clock_timestamp())))
        for offset in range(0, count, 1000):
            batch = ids[offset : offset + 1000]
            c.execute(insert(goods).values([{"goods_id": pid} for pid in batch]))
            c.execute(
                insert(goods_monitor_targets).values(
                    [
                        {
                            "goods_id": pid,
                            "add_source": "local_scale_fixture",
                            "next_scheduled_slot": slot,
                        }
                        for pid in batch
                    ]
                ),
            )
        fixture_seconds = time.monotonic() - started
        planning_started = time.monotonic()
        planned = create_manual(c, kind="goods", idempotency_key=prefix, target_ids=ids)
        scheduled = create_due(c, kind="goods")
        plan_seconds = time.monotonic() - planning_started
        prior_reserved = int(
            c.scalar(select(func.coalesce(func.sum(monitor_access_budget.c.requests_used), 0)))
        )
    if scheduled["planned"] < count:
        raise AssertionError("Daily scheduling omitted the local cohort")
    # Execute an explicit separate cohort; the large plan remains plan-only.
    execute_ids = ids[:execute_limit]
    requests = 0

    def handle(request):
        nonlocal requests
        requests += 1
        pid = request.url.params["item_id"]
        return httpx.Response(
            200,
            json={
                "success": True,
                "error_code": 0,
                "data": {
                    "template_data": [
                        {
                            "descriptionMain": {"itemId": pid, "name": "本地受控PPT样本"},
                            "priceH5": {"itemAnalysisDataText": "已售120"},
                            "bottomBarMainH5": {"price": 990},
                        }
                    ]
                },
            },
        )

    elapsed = 0.0
    success = 0
    if execute_ids:
        with engine.begin() as c:
            replay = create_manual(
                c, kind="goods", idempotency_key=prefix + "protocol", target_ids=execute_ids
            )
        started = time.monotonic()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            for _ in range((execute_limit + 99) // 100):
                result = await run_once(
                    engine,
                    task_id=replay["task_id"],
                    client=client,
                    data_root=output.parent / "benchmark-evidence",
                    gate=AccessGate(
                        engine,
                        max_inflight=20,
                        hourly_limit=prior_reserved + execute_limit + 100,
                        round_limit=execute_limit + 100,
                        jitter=(0, 0),
                    ),
                )
                if result.get("requires_attention") or result["status"] not in (
                    "completed",
                    "partial_completed",
                ):
                    raise RuntimeError("Controlled protocol execution did not complete")
        elapsed = time.monotonic() - started
        with engine.connect() as c:
            success = c.scalar(
                select(func.count())
                .select_from(goods_monitor_observations)
                .where(
                    goods_monitor_observations.c.task_id == replay["task_id"],
                    goods_monitor_observations.c.fetch_status.in_(("success", "partial_success")),
                )
            )
    result = {
        "validation_kind": "isolated_local_pg_and_mock_http",
        "external_requests": 0,
        "planned_goods": planned["planned"],
        "planned_shards": planned["shards"],
        "fixture_seconds": round(fixture_seconds, 3),
        "planning_seconds": round(plan_seconds, 3),
        "scheduled_goods": scheduled["planned"],
        "scheduled_shards": scheduled["shards"],
        "protocol_goods": execute_limit,
        "protocol_success_observations": success,
        "mock_requests": requests,
        "protocol_seconds": round(elapsed, 3),
        "mock_goods_per_second": round(success / elapsed, 3) if elapsed else None,
        "real_platform_capacity_verified": False,
    }
    if planned["planned"] != count or success != execute_limit or requests != execute_limit:
        raise AssertionError("Local capacity/protocol reconciliation mismatch")
    write_status(output, result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=100000)
    parser.add_argument("--execute-limit", type=int, default=200)
    parser.add_argument("--output", type=Path, default=Path("data/validation/scale.json"))
    args = parser.parse_args()
    settings = load_settings()
    engine = create_engine(settings.database_url.get_secret_value())
    try:
        with engine.connect() as c:
            if c.scalar(text("select current_database()")) != settings.expected_database:
                raise ValueError("Test database identity mismatch")
        print(
            json.dumps(
                asyncio.run(
                    benchmark(
                        engine,
                        count=args.count,
                        execute_limit=args.execute_limit,
                        output=args.output,
                    )
                )
            )
        )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()

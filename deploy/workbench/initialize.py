"""One-time post-restore enrollment baseline; ordinary releases never call this."""

import argparse
import json
from pathlib import Path

from sqlalchemy import create_engine, select, text, update

from xhs_platform.catalog.store import audit
from xhs_platform.core.config import load_settings
from xhs_platform.db.task_schema import tasks
from xhs_platform.monitoring.runs import create_manual
from xhs_platform.monitoring.targets import KEYS, TABLES, control_target, next_slot
from xhs_platform.tasks.service import control
from xhs_platform.workbench.enrichment import cached
from xhs_platform.workbench.schema import accounts


def initialize(conn, exclusions):
    import os

    os.environ["XHS_MONITOR_SCHEDULE_HOUR"] = "0"
    conn.execute(
        select(
            __import__("sqlalchemy").func.pg_advisory_xact_lock(
                __import__("sqlalchemy").func.hashtext("workbench-first-cloud-initialize")
            )
        )
    )
    removed = {}
    for kind in ("goods", "shop"):
        table, key = TABLES[kind], KEYS[kind]
        removed[kind] = set(exclusions.get(kind, []))
        for pid in sorted(removed[kind]):
            if conn.scalar(select(table.c.id).where(table.c[key] == pid)):
                control_target(conn, kind, pid, "remove")
    conn.execute(
        update(accounts)
        .where(accounts.c.username.in_(exclusions.get("disable_accounts", [])))
        .values(enabled=False)
    )
    cancelled = []
    for task in conn.execute(
        select(tasks).where(
            tasks.c.task_type.in_(["monitor_goods_run", "monitor_shops_run"]),
            ~tasks.c.status.in_(["completed", "partial_completed", "failed", "cancelled"]),
        )
    ).mappings():
        kind = task["request_json"].get("kind")
        ids = set(task["request_json"].get("target_ids", []))
        if ids and ids <= removed.get(kind, set()):
            control(conn, task["id"], "cancel")
            cancelled.append(str(task["id"]))
    at = conn.scalar(text("select clock_timestamp()"))
    result = {
        "at": at.isoformat(),
        "excluded": {k: sorted(v) for k, v in removed.items()},
        "cancelled_sample_tasks": cancelled,
        "plans": [],
        "targets": {},
    }
    for kind in ("goods", "shop"):
        table, key = TABLES[kind], KEYS[kind]
        rows = list(
            conn.execute(
                select(table).where(table.c.status == "active").with_for_update()
            ).mappings()
        )
        result["targets"][kind] = [dict(row) for row in rows]
        pending = set()
        for request in conn.scalars(
            select(tasks.c.request_json).where(
                tasks.c.task_type
                == ("monitor_goods_run" if kind == "goods" else "monitor_shops_run"),
                tasks.c.status.in_(["pending", "leased", "running", "retry_wait", "paused"]),
            )
        ):
            pending.update(request.get("target_ids", []))
        missing = [
            row[key]
            for row in rows
            if row[key] not in pending and not cached(conn, kind, row[key], at)
        ]
        if missing:
            result["plans"].append(
                create_manual(
                    conn, kind=kind, idempotency_key="first-cloud-initialize-v1", target_ids=missing
                )
            )
        if rows:
            conn.execute(
                update(table)
                .where(table.c[key].in_([row[key] for row in rows]))
                .values(next_scheduled_slot=next_slot(at))
            )
    audit(
        conn,
        "first_cloud_initialize",
        "Preserve real members, retire explicit preview fixtures, initialize missing tasks once",
        sum(len(v) for v in result["targets"].values()),
        target_type="monitor",
        target_ref="first-cloud-initialize-v1",
    )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exclude-manifest", type=Path)
    args = parser.parse_args()
    settings = load_settings()
    output = settings.monitor_data_root / "monitor/first-cloud-initialize.json"
    if output.exists():
        print(json.dumps({"status": "already_initialized"}))
        return
    exclusions = json.loads(args.exclude_manifest.read_text()) if args.exclude_manifest else {}
    engine = create_engine(settings.database_url.get_secret_value())
    try:
        with engine.begin() as conn:
            actual = conn.scalar(text("select current_database()"))
            if actual != settings.expected_database or actual != "xhs_workbench":
                raise RuntimeError("Only the new cloud workbench database may be initialized")
            result = initialize(conn, exclusions)
        from xhs_platform.monitoring.status import write_status

        write_status(output, result)
        print(
            json.dumps(
                {
                    "status": "initialized",
                    "active": {kind: len(rows) for kind, rows in result["targets"].items()},
                    "sample_tasks_cancelled": len(result["cancelled_sample_tasks"]),
                }
            )
        )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()

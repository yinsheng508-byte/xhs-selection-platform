"""Independent timer entry using the existing natural-day C2 planner."""

import argparse
import asyncio
import json
import os
import signal
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine

from xhs_platform.core.config import load_settings
from xhs_platform.monitoring.runs import create_due


def tick(engine, access_state=None):
    if access_state and access_state.user_held():
        return [{"status": "user_hold", "planned": 0}]
    with engine.begin() as conn:
        return [create_due(conn, kind=kind) for kind in ("goods", "shop")]


async def serve(engine, *, once=False, interval=30, data_root=Path("data"), access_state=None, stop_event=None):
    stop = stop_event or asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    job=None
    offline={}
    while not stop.is_set():
        from xhs_platform.monitoring.status import write_status
        from xhs_platform.display.maintenance import offline_tick
        # Isolated failures remain visible and do not stop scheduling/heartbeat.
        try:
            if job is not None and job.done():
                completed=job;job=None;offline=completed.result()
            if job is None:
                job=asyncio.create_task(asyncio.to_thread(offline_tick,engine,data_root,access_state=access_state))
            if once:
                await job
                offline=job.result();job=None
            elif not job.done():
                offline={'status':'busy'}
        except Exception as exc:
            offline = {'status':'failed','error_type':type(exc).__name__}
        value = {"offline":offline,"event": "monitor_schedule", "at": datetime.now(UTC).isoformat(), "schedule_hour": int(os.environ.get("XHS_MONITOR_SCHEDULE_HOUR", "0")), "plans": tick(engine, access_state)}
        write_status(data_root / "monitor" / "scheduler.json", value)
        print(json.dumps(value, default=str), flush=True)
        if once:
            break
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except TimeoutError:
            pass
    # Finish the one existing maintenance context before disposing its engine.
    if job is not None:
        await job


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    settings = load_settings()
    os.environ["XHS_MONITOR_SCHEDULE_HOUR"] = str(settings.monitor_schedule_hour)
    engine = create_engine(settings.database_url.get_secret_value())
    try:
        from xhs_platform.monitoring.readiness import verify_database
        verify_database(engine, settings.expected_database)
        from xhs_platform.monitoring.access_state import AccessState
        asyncio.run(serve(engine, once=args.once, data_root=settings.monitor_data_root,
                          access_state=AccessState(settings.monitor_access_state)))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()

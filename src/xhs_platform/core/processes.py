"""Explicit bootstrap idle only. No devices, network, queues, or business heartbeat."""

import argparse
import json
import os
import signal
import sys
import threading
from datetime import UTC, datetime


def emit(component, event):
    print(
        json.dumps(
            {
                "timestamp": datetime.now(UTC).isoformat(),
                "component": component,
                "event": event,
                "mode": "bootstrap_idle",
                "pid": os.getpid(),
            }
        ),
        flush=True,
    )


def monitor_main():
    if "--bootstrap-idle" not in sys.argv[1:]:
        from xhs_platform.monitoring.worker import main

        return main()
    parser = argparse.ArgumentParser(description="Monitor Worker entry; business not implemented")
    parser.add_argument(
        "--bootstrap-idle",
        action="store_true",
        help="Validate process lifetime only; performs no monitoring",
    )
    args = parser.parse_args()
    if not args.bootstrap_idle:
        parser.exit(2, "Business worker is not implemented; use --bootstrap-idle explicitly.\n")
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    emit("monitor-worker", "bootstrap_idle_started")
    stop.wait()
    emit("monitor-worker", "bootstrap_idle_stopped")


def mobile_main():
    from xhs_platform.mobile.goods.runner import main

    main()

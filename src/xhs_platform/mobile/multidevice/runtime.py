"""Production wiring to existing G01/G02 and all four collection handlers."""

import json
import os
import secrets
import signal
import threading
from datetime import UTC, datetime
from pathlib import Path

from xhs_platform.contracts.core import CoreError
from xhs_platform.mobile.actions import MobileTools
from xhs_platform.mobile.capture.proxy import atomic_json, private_directory
from xhs_platform.mobile.device import DeviceSession
from xhs_platform.mobile.goods.client import Center
from xhs_platform.mobile.goods.collector import GoodsCollector
from xhs_platform.mobile.goods.navigation import Actions
from xhs_platform.mobile.goods.runner import capture_runtime_ready
from xhs_platform.mobile.multidevice.capture import CaptureFactory
from xhs_platform.mobile.multidevice.config import Configuration
from xhs_platform.mobile.multidevice.identity import Identities
from xhs_platform.mobile.multidevice.outbox import SlotOutbox
from xhs_platform.mobile.multidevice.runner import Runner
from xhs_platform.outbox.store import Outbox


def handler_types():
    from xhs_platform.mobile.notes.collector import NotesCollector
    from xhs_platform.mobile.shops.collector import ShopCollector
    from xhs_platform.mobile.comments.collector import CommentCollector

    return {
        "collect_goods": GoodsCollector,
        "collect_notes": NotesCollector,
        "collect_shop_goods": ShopCollector,
        "collect_note_comments": CommentCollector,
    }


class DeviceRuntime:
    def __init__(self, config, device, box, identities, stop, progress):
        self.config, self.device, self.identities, self.stop = config, device, identities, stop
        self.progress = progress
        self.center = Center(config.api_url)
        self.box = SlotOutbox(box, device.device_id, len(config.devices))
        self.capture = CaptureFactory(config, device)
        self.session = DeviceSession(
            device.device_id,
            device.serial,
            adb_path=config.adb_path,
            evidence_root=config.evidence_root / device.namespace / "ui",
        )
        self.tools = MobileTools(self.session, {"test_run_id": "collector-device-startup"})
        prefix = self.capture.evidence_root.resolve().relative_to(
            (Path.cwd() / "data/evidence").resolve()
        ).as_posix()
        self.handlers = {
            kind: cls(
                self.center,
                self.tools,
                self.box,
                device.device_id,
                self.capture,
                evidence_root=self.capture.evidence_root,
                evidence_prefix=prefix,
                progress=lambda value: progress(device.device_id, **value),
                **({"seller_probe_factory": self.seller_probe_factory}
                   if kind in {"collect_goods", "collect_shop_goods"} else {}),
            )
            for kind, cls in handler_types().items()
            if kind in device.task_types
        }

    def seller_probe_factory(self, gid):
        from xhs_platform.mobile.goods.seller_probe import SellerProbe

        return SellerProbe(
            self.capture.backend_factory(self.config.adb_path, self.device.serial),
            interpreter=self.config.capture_python,
            confdir=self.config.confdir,
            port=self.device.capture_port,
            state_directory=self.config.state_directory,
            goods_id=gid,
        )

    def prepare(self):
        if self.stop.is_set():
            raise CoreError("PROCESS_INTERRUPTED", "conflict")
        if self.session.sdk is None or self.session.quarantined:
            # prepare only performs reads before claiming a shard. A broken read
            # may rebuild its owned executor; an uncertain business mutation
            # instead exits the slot through disposition and never reaches here.
            Actions(self.tools).step(
                "device.connect", reconcile=self.device.reconcile or self.session.quarantined
            )
        if self.session.status()["adb_state"] != "device":
            raise CoreError("DEVICE_OFFLINE", "technical", retryable=True)
        self.identities.bind(self.device.device_id, self.session.identity)
        # SDK verifies the boot on every read. Never trust a stale connection address.
        Actions(self.tools).step("ui.dump")

    def execute(self, shard, lease):
        self.box.bind(shard)
        return self.handlers[shard["shard_type"]].execute(shard, lease)

    def close(self):
        cleanup = True
        for collector in self.handlers.values():
            if collector.manager is not None:
                try:
                    collector.manager.stop()
                except Exception:  # noqa: BLE001 -- cleanup must attempt every owned resource
                    cleanup = False
                else:
                    collector.manager = None
        cleanup = self.session.close() and cleanup
        self.progress(
            self.device.device_id,
            executor_closed=cleanup,
            quarantined=self.session.quarantined,
            **(
                {"state": "unhealthy", "last_error_code": "SLOT_CLEANUP_FAILED"}
                if not cleanup
                else {}
            ),
        )
        self.center.close()
        if not cleanup:
            raise CoreError("SLOT_CLEANUP_FAILED", "technical")


def run(config):
    config = Configuration.model_validate(config)
    if not config.allow_temporary_proxy:
        raise CoreError(
            "COLLECTOR_CONFIGURATION_INVALID",
            "validation",
            message="Explicit temporary proxy opt-in required",
        )
    if not capture_runtime_ready(config.capture_python):
        raise CoreError("CAPTURE_RUNTIME_UNAVAILABLE", "validation")
    private_directory(config.status_path.parent)
    stop = threading.Event()
    previous = {}
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous[sig] = signal.signal(sig, lambda *_: stop.set())
    identities = Identities()
    center = Center(config.api_url)
    try:
        with Outbox(config.outbox_path) as box:

            def progress(value):
                row = {
                    "timestamp": datetime.now(UTC).isoformat(),
                    "mode": "mobile_collection",
                    "pid": os.getpid(),
                    **value,
                }
                atomic_json(config.status_path, row)
                fd = os.open(
                    config.status_path.with_suffix(".events.jsonl"),
                    os.O_WRONLY | os.O_CREAT | os.O_APPEND,
                    0o600,
                )
                with os.fdopen(fd, "a") as stream:
                    stream.write(json.dumps(row, ensure_ascii=False) + "\n")

            runner = Runner(
                config,
                center,
                box,
                lambda device, event, update: DeviceRuntime(
                    config, device, box, identities, event, update
                ),
                stop=stop,
                progress=progress,
            )
            from xhs_platform.mobile.capture.ipc import Control
            from xhs_platform.mobile.multidevice.control import control_path
            path = control_path(config.status_path)
            private_directory(path.parent)
            control = Control(path, runner.control,
                              authkey=secrets.token_urlsafe(32) if os.name == "nt" else None)
            control.start()
            try:
                result = runner.run()
            finally:
                control.stop()
            progress(result)
            return result
    finally:
        center.close()
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def main():
    import argparse

    parser = argparse.ArgumentParser(description="One Agent, one or two serial device slots")
    parser.add_argument("--config", type=Path, required=True, help="Private local collector JSON")
    args = parser.parse_args()
    try:
        result = run(json.loads(args.config.read_text()))
    except (ValueError, OSError):
        print(
            json.dumps(
                {"error": {"code": "COLLECTOR_CONFIGURATION_INVALID", "category": "validation"}}
            )
        )
        raise SystemExit(2) from None
    except CoreError as exc:
        print(json.dumps({"error": exc.json()}))
        raise SystemExit(1) from None
    print(json.dumps(result, ensure_ascii=False))
    if any(
        s.get("state") in ("paused", "unhealthy", "offline")
        for s in result["device_slots"].values()
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()

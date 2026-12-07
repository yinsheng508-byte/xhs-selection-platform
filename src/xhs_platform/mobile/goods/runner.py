"""One device, one active shard across explicitly enabled collection handlers."""

import subprocess
import threading
from pathlib import Path

from xhs_platform.contracts.core import CoreError
from xhs_platform.mobile.goods.client import Lease


def capture_runtime_ready(interpreter: Path) -> bool:
    """Check the configured child environment before claiming a business shard."""
    try:
        result = subprocess.run(
            [
                str(interpreter.absolute()),
                "-I",
                "-c",
                (
                    "import importlib.util; assert importlib.util.find_spec('xhs_platform') "
                    "and importlib.util.find_spec('mitmproxy')"
                ),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


class Runner:
    def __init__(
        self,
        center,
        actions,
        outbox,
        *,
        device_id,
        instance_key,
        host_id,
        stop=None,
        task_types=None,
        task_id=None,
    ):
        self.center, self.actions, self.outbox = center, actions, outbox
        self.device_id, self.instance_key, self.host_id = device_id, instance_key, host_id
        self.stop = stop or threading.Event()
        self.agent_id = None
        self.task_id = str(task_id) if task_id else None
        self.task_types = ["collect_goods"] if task_types is None else list(task_types)
        if (
            not self.task_types
            or len(set(self.task_types)) != len(self.task_types)
            or any(
                t not in {"collect_goods", "collect_notes", "collect_shop_goods", "collect_note_comments"}
                for t in self.task_types
            )
        ):
            raise ValueError("Explicit supported mobile task types required")

    def register(self):
        result = self.center.request(
            "POST",
            "/agents/register",
            {
                "stable_instance_key": self.instance_key,
                "host_id": self.host_id,
                "producer_name": "mobile-collector",
                "producer_version": "0.1.0",
                "capabilities": ["mobile_collection"],
                "resource_slots": [self.device_id],
            },
        )
        self.agent_id = result["agent_id"]

    def run(self, execute, *, drain=False, once=False):
        self.register()
        reports = []
        while not self.stop.is_set():
            value = self.center.request(
                "POST",
                "/shards/claim",
                {
                    "agent_id": self.agent_id,
                    "capability": "mobile_collection",
                    "resource_slot": self.device_id,
                    "task_types": self.task_types,
                    **({"task_id": self.task_id} if self.task_id else {}),
                },
            )
            shard = value["shard"]
            if not shard:
                if getattr(self, "on_idle", None):
                    self.on_idle()
                if drain:
                    break
                self.stop.wait(2)
                continue
            lease = Lease(self.center, self.agent_id, shard, self.stop).start()
            try:
                report = execute(shard, lease)
                reports.append(report)
                if report.get("device_blocked"):
                    break
            except CoreError as exc:
                # Never claim a new keyword after device/risk/uncertain cleanup failure.
                reports.append(
                    {"shard_id": str(shard["id"]), "error": exc.json(), "device_blocked": True}
                )
                break
            finally:
                lease.close()
            if once:
                break
        return reports


def main():
    import argparse
    import json
    import os
    import signal
    import socket
    from datetime import UTC, datetime
    from pathlib import Path
    from typing import Literal

    from pydantic import BaseModel, ConfigDict, Field

    from xhs_platform.mobile.actions import MobileTools
    from xhs_platform.mobile.capture.proxy import AdbBackend, atomic_json
    from xhs_platform.mobile.capture.runtime import ManagedCapture
    from xhs_platform.mobile.device import DeviceSession
    from xhs_platform.mobile.device.session import DEFAULT_ADB
    from xhs_platform.mobile.goods.client import Center
    from xhs_platform.mobile.goods.collector import GoodsCollector
    from xhs_platform.mobile.goods.navigation import Actions
    from xhs_platform.outbox.store import Outbox

    class Configuration(BaseModel):
        model_config = ConfigDict(extra="forbid")
        device_id: str
        serial: str
        api_url: str = "http://127.0.0.1:18000"
        adb_path: str = DEFAULT_ADB
        capture_python: Path = Path("data/capture-runtime/bin/python")
        confdir: Path = Path.home() / ".mitmproxy"
        outbox_path: Path = Path("data/collector-agent.db")
        evidence_root: Path = Path("data/evidence/goods")
        status_path: Path = Path("data/runtime/goods-status.json")
        instance_key: str = "goods-collector"
        host_id: str = socket.gethostname()
        capture_port: int = 18889
        allow_temporary_proxy: bool = False
        reconcile: bool = False
        drain: bool = False
        once: bool = False
        task_id: str | None = None
        campaign_state: Path | None = None
        campaign_context: Path | None = None
        task_types: list[Literal["collect_goods", "collect_notes", "collect_shop_goods", "collect_note_comments"]] = Field(
            default_factory=lambda: ["collect_goods"], min_length=1, max_length=4
        )

    parser = argparse.ArgumentParser(description="Single-device autonomous keyword goods collector")
    parser.add_argument(
        "--config", type=Path, required=True, help="Private JSON device/runtime configuration"
    )
    args = parser.parse_args()
    try:
        raw = json.loads(args.config.read_text())
        if "devices" in raw:
            from xhs_platform.mobile.multidevice.runtime import main as multidevice_main
            return multidevice_main()
        config = Configuration.model_validate(raw)
        from urllib.parse import urlsplit

        u = urlsplit(config.api_url)
        if (
            not config.device_id.strip()
            or not config.serial.strip()
            or u.scheme != "http"
            or u.hostname not in ("127.0.0.1", "localhost")
        ):
            raise ValueError("Explicit local device and center required")
        if not config.allow_temporary_proxy:
            raise ValueError("Temporary proxy must be explicitly enabled in configuration")
    except (ValueError, OSError):
        print(
            json.dumps(
                {"error": {"code": "COLLECTOR_CONFIGURATION_INVALID", "category": "validation"}}
            )
        )
        raise SystemExit(2) from None
    if config.campaign_state:
        from xhs_platform.mobile.campaign.runtime import main as campaign_main
        return campaign_main(config)
    if not capture_runtime_ready(config.capture_python):
        print(
            json.dumps({"error": {"code": "CAPTURE_RUNTIME_UNAVAILABLE", "category": "validation"}})
        )
        raise SystemExit(2)
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    center = Center(config.api_url)
    session = DeviceSession(
        config.device_id,
        config.serial,
        adb_path=config.adb_path,
        evidence_root=config.evidence_root / "ui",
    )
    tools = MobileTools(session, {"test_run_id": "collector-device-startup"})
    config.status_path.parent.mkdir(parents=True, exist_ok=True)
    last = {}

    def progress(value):
        last.update(value)
        payload = {
            "timestamp": datetime.now(UTC).isoformat(),
            "pid": os.getpid(),
            "mode": value.get("mode", "mobile_collection"),
            **last,
        }
        atomic_json(config.status_path, payload)

    progress({"phase": "starting", "device_id": config.device_id})
    try:
        Actions(tools).step("device.connect", reconcile=config.reconcile)
        with Outbox(config.outbox_path) as box:

            def factory(ctx, seconds):
                return ManagedCapture(
                    AdbBackend(config.adb_path, config.serial),
                    interpreter=config.capture_python.absolute(),
                    confdir=config.confdir,
                    evidence_root=config.evidence_root / "responses",
                    port=config.capture_port,
                    seconds=seconds,
                )

            def seller_probe_factory(gid):
                from xhs_platform.mobile.goods.seller_probe import SellerProbe
                from xhs_platform.mobile.capture.proxy import DEFAULT_STATE

                return SellerProbe(
                    AdbBackend(config.adb_path, config.serial),
                    interpreter=config.capture_python,
                    confdir=config.confdir,
                    port=config.capture_port,
                    state_directory=DEFAULT_STATE,
                    goods_id=gid,
                )

            collector = GoodsCollector(
                center,
                tools,
                box,
                config.device_id,
                factory,
                evidence_root=config.evidence_root / "responses",
                evidence_prefix=(
                    (config.evidence_root / "responses")
                    .absolute()
                    .relative_to((Path.cwd() / "data/evidence").resolve())
                ).as_posix(),
                progress=lambda value: progress(value | {"mode": "goods_collection"}),
                seller_probe_factory=seller_probe_factory,
            )
            if config.campaign_context:
                from xhs_platform.mobile.campaign.state import CampaignState
                activity = CampaignState.from_path(config.campaign_context).read()
                if (config.task_id not in activity["task_ids"] or
                        config.device_id != activity["device_id"] or config.serial != activity["serial"]):
                    raise CoreError("CAMPAIGN_ATTRIBUTION_MISMATCH", "risk")
                from xhs_platform.mobile.campaign.collector import ActivityCollector
                collector = ActivityCollector(center, tools, box, config.device_id, factory,
                    activity=activity, evidence_root=collector.evidence_root,
                    evidence_prefix=collector.evidence_prefix, progress=collector.progress.write)
            handlers = {"collect_goods": collector}
            if "collect_notes" in config.task_types:
                from xhs_platform.mobile.notes.collector import NotesCollector

                handlers["collect_notes"] = NotesCollector(
                    center,
                    tools,
                    box,
                    config.device_id,
                    factory,
                    evidence_root=config.evidence_root / "responses",
                    evidence_prefix=collector.evidence_prefix,
                    progress=lambda value: progress(value | {"mode": "notes_collection"}),
                )
            if "collect_note_comments" in config.task_types:
                from xhs_platform.mobile.comments.collector import CommentCollector

                handlers["collect_note_comments"] = CommentCollector(
                    center, tools, box, config.device_id, factory,
                    evidence_root=collector.evidence_root,
                    evidence_prefix=collector.evidence_prefix,
                    progress=lambda value: progress(value | {"mode": "comment_collection"}),
                )
            runner = Runner(
                center,
                Actions(tools),
                box,
                device_id=config.device_id,
                instance_key=config.instance_key,
                host_id=config.host_id,
                stop=stop,
                task_types=config.task_types,
                task_id=config.task_id,
            )
            if "collect_shop_goods" in config.task_types:
                from xhs_platform.mobile.shops.collector import ShopCollector

                handlers["collect_shop_goods"] = ShopCollector(
                    center,
                    tools,
                    box,
                    config.device_id,
                    factory,
                    evidence_root=collector.evidence_root,
                    evidence_prefix=collector.evidence_prefix,
                    progress=lambda value: progress(value | {"mode": "shop_collection"}),
                    seller_probe_factory=seller_probe_factory,
                )

            runner.on_idle = lambda: progress(
                {"phase": "idle", "mode": "mobile_collection", **box.summary()}
            )

            def execute(shard, lease):
                return handlers[shard["shard_type"]].execute(shard, lease)

            reports = runner.run(execute, drain=config.drain, once=config.once)
            print(
                json.dumps({"status": "finished", "reports": reports}, ensure_ascii=False),
                flush=True,
            )
    except CoreError as exc:
        progress({"phase": "blocked", "error_code": exc.error.code})
        print(json.dumps({"error": exc.json()}, ensure_ascii=False), flush=True)
        raise SystemExit(1) from None
    finally:
        closed = session.close()
        progress(
            {"phase": "stopped", "executor_closed": closed, "quarantined": session.quarantined}
        )
        center.close()


if __name__ == "__main__":
    main()

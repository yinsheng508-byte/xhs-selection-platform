"""One Agent registration, independent serial slots and bounded shared heartbeat."""

import threading
import time

from xhs_platform.contracts.core import CoreError
from xhs_platform.mobile.capture.models import CaptureError
from xhs_platform.mobile.goods.client import Lease
from xhs_platform.mobile.multidevice.control import held, write_hold
from xhs_platform.mobile.multidevice.recovery import disposition
from xhs_platform.mobile.output import ProgressOutput


class Runner:
    def __init__(
        self, config, center, box, runtime_factory, *, stop=None, progress=None, lease_factory=Lease
    ):
        self.config, self.center, self.box = config, center, box
        self.runtime_factory, self.lease_factory = runtime_factory, lease_factory
        self.stop = stop or threading.Event()
        self.progress = ProgressOutput(progress)
        self.mutex = threading.RLock()
        self.agent_id = None
        self.slots = {
            d.device_id: {"device_id": d.device_id, "state": "idle"} for d in config.devices
        }
        self.slot_stops = {d.device_id: threading.Event() for d in config.devices}
        self.reports = []
        self.holds = set()
        self.closed_slots = set()

    def update(self, slot_id, **value):
        with self.mutex:
            self.slots[slot_id].update(value)
            snapshot = self.snapshot()
        self.progress(snapshot)

    def snapshot(self):
        with self.mutex:
            return {
                "agent_id": self.agent_id,
                "output": self.progress.status(),
                "device_slots": {k: dict(v) for k, v in self.slots.items()},
                **self.box.summary(),
            }

    def control(self, method, payload):
        device = next((d for d in self.config.devices if d.device_id == payload.get("device_id")
                       and d.serial == payload.get("serial")), None)
        if device is None:
            raise CaptureError("slot_target_mismatch", "validation")
        if method not in {"hold", "status"}:
            raise CaptureError("invalid_control", "validation")
        if method == "hold":
            write_hold(self.config, device)
        with self.mutex:
            if method == "hold":
                self.holds.add(device.device_id)
                self.slot_stops[device.device_id].set()
                self.slots[device.device_id].update(hold_requested=True,
                    hold_ack=device.device_id in self.closed_slots)
            return dict(self.slots[device.device_id])

    def _slot(self, device):
        runtime = None
        failures = 0
        try:
            if held(self.config, device):
                self.holds.add(device.device_id)
                self.update(device.device_id, state="held", hold_requested=True, hold_ack=True)
                return
            runtime = self.runtime_factory(device, self.slot_stops[device.device_id], self.update)
            while not self.stop.is_set() and not self.slot_stops[device.device_id].is_set():
                try:
                    runtime.prepare()
                    failures = 0
                except CoreError as exc:
                    failures += 1
                    self.update(
                        device.device_id,
                        state="paused"
                        if exc.error.category == "risk"
                        else "offline"
                        if failures < 2
                        else "unhealthy",
                        last_error_code=exc.error.code,
                    )
                    if exc.error.category in ("risk", "conflict", "validation") or failures >= 2:
                        break
                    if self.config.drain:
                        break
                    self.stop.wait(self.config.poll_seconds)
                    continue
                self.update(
                    device.device_id, state="idle", task_id=None, shard_id=None, attempt_id=None
                )
                try:
                    shard = runtime.center.request(
                        "POST",
                        "/shards/claim",
                        {
                            "agent_id": self.agent_id,
                            "capability": "mobile_collection",
                            "resource_slot": device.device_id,
                            "task_types": device.task_types,
                        },
                    )["shard"]
                except CoreError as exc:
                    self.update(device.device_id, last_error_code=exc.error.code)
                    if self.config.drain or exc.error.category != "technical":
                        break
                    self.stop.wait(self.config.poll_seconds)
                    continue
                if not shard:
                    if self.config.drain:
                        break
                    self.stop.wait(self.config.poll_seconds)
                    continue
                self.update(
                    device.device_id,
                    state="running",
                    task_id=str(shard["task_id"]),
                    shard_id=str(shard["id"]),
                    attempt_id=str(shard["attempt_id"]),
                )
                lease = self.lease_factory(
                    runtime.center, self.agent_id, shard, self.slot_stops[device.device_id]
                ).start()
                try:
                    report = runtime.execute(shard, lease)
                    with self.mutex:
                        self.reports.append(report)
                        del self.reports[:-100]
                    state = disposition(report)
                    if state == "idle":
                        self.update(
                            device.device_id,
                            state=state,
                            last_task_id=str(shard["task_id"]),
                            last_shard_id=str(shard["id"]),
                            task_id=None,
                            shard_id=None,
                            attempt_id=None,
                        )
                    else:
                        self.update(device.device_id, state=state)
                    if state in ("paused", "unhealthy"):
                        break
                except Exception as exc:  # noqa: BLE001 -- per-slot failure boundary, sanitize output  # A slot failure must never escape into another slot.
                    code = exc.error.code if isinstance(exc, CoreError) else "SLOT_EXECUTION_FAILED"
                    self.update(device.device_id, state="unhealthy", last_error_code=code)
                    break
                finally:
                    lease.close()
                if self.config.once:
                    break
        except Exception as exc:  # noqa: BLE001 -- per-slot failure boundary, sanitize output
            self.update(
                device.device_id,
                state="unhealthy",
                last_error_code=exc.error.code
                if isinstance(exc, CoreError)
                else "SLOT_START_FAILED",
            )
        finally:
            closed = True
            if runtime is not None:
                try:
                    runtime.close()
                except Exception:  # noqa: BLE001 -- close failure is quarantined to this slot
                    closed = False
                    self.update(
                        device.device_id, state="unhealthy", last_error_code="SLOT_CLEANUP_FAILED"
                    )
            with self.mutex:
                if closed:
                    self.closed_slots.add(device.device_id)
                requested = device.device_id in self.holds
            if requested:
                self.update(device.device_id, state="held" if closed else "unhealthy",
                            hold_requested=True, hold_ack=closed)

    def run(self):
        self.agent_id = self.center.request(
            "POST",
            "/agents/register",
            {
                "stable_instance_key": self.config.instance_key,
                "host_id": self.config.host_id,
                "producer_name": "mobile-collector",
                "producer_version": "0.1.0",
                "capabilities": ["mobile_collection"],
                "resource_slots": [d.device_id for d in self.config.devices],
            },
        )["agent_id"]
        threads = [
            threading.Thread(target=self._slot, args=(d,), name="mobile-" + d.namespace)
            for d in self.config.devices
        ]
        for thread in threads:
            thread.start()
        heartbeat_at = 0
        try:
            while any(t.is_alive() for t in threads):
                if self.stop.is_set():
                    for event in self.slot_stops.values():
                        event.set()
                if time.monotonic() >= heartbeat_at:
                    try:
                        snapshot = self.snapshot()
                        summary = {key: snapshot[key] for key in (
                            "pending_count", "pending_bytes", "blocked_count", "device_slots"
                        )}
                        self.center.request(
                            "POST",
                            "/agents/" + str(self.agent_id) + "/heartbeat",
                            {"runtime_summary": summary},
                        )
                    except CoreError:
                        pass  # Per-shard renewal remains independent and authoritative.
                    heartbeat_at = time.monotonic() + 10
                for thread in threads:
                    thread.join(timeout=0.1)
        finally:
            for event in self.slot_stops.values():
                event.set()
            for thread in threads:
                thread.join()
        return {"status": "finished", "reports": self.reports, **self.snapshot()}

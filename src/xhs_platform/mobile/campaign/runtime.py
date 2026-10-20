"""Serial activity lifecycle; actual UI work stays in the existing bounded runner."""

import json
import os
import signal
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from xhs_platform.contracts.core import CoreError, digest
from xhs_platform.core.config import load_settings
from xhs_platform.mobile.campaign.pacing import Timing, batch_delay
from xhs_platform.mobile.campaign.state import CampaignState
from xhs_platform.mobile.campaign.summary import compact
from xhs_platform.mobile.capture.proxy import atomic_json
from xhs_platform.mobile.goods.client import Center
from xhs_platform.mobile.output import ProgressOutput

TERMINAL = {"completed", "partial_completed", "failed", "cancelled"}


def source_info():
    import hashlib

    from xhs_platform.mobile.capture import sidecar
    from xhs_platform.mobile.device import session
    from xhs_platform.mobile.goods import collector
    path = Path(collector.__file__).resolve()
    return {"collector": str(path), "collector_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "python": sys.executable, "runtime": str(Path(__file__).resolve()),
            "sdk": str(Path(session.__file__).resolve()), "sidecar": str(Path(sidecar.__file__).resolve())}


def active_child(record):
    pid = record.get("collector_pid")
    if not pid:
        return False
    result = subprocess.run(["ps", "-p", str(pid), "-o", "command="],
                            capture_output=True, timeout=3, check=False)
    command = result.stdout
    return bool(b"xhs_platform.mobile.goods.runner" in command
                and str(record.get("config_path", "missing")).encode() in command)


def qualified_ids(value):
    """Formal activity observations only; never use another task's latest catalog fields."""
    if not value["task_ids"]:
        return set()
    from uuid import UUID

    from sqlalchemy import select

    from xhs_platform.db.catalog_schema import collection_observations as observations
    from xhs_platform.mobile.campaign.rules import qualifies
    from xhs_platform.selection.queries import connection
    found, fields = set(), {}
    with connection(load_settings()) as conn:
        if conn.engine.url.database != value["database"]:
            raise CoreError("CAMPAIGN_DATABASE_MISMATCH", "validation")
        query = select(observations.c.entity_platform_id, observations.c.fields_json).where(
            observations.c.entity_type == "goods",
            observations.c.task_id.in_([UUID(i) for i in value["task_ids"]]),
        ).order_by(observations.c.observed_at, observations.c.id)
        for row in conn.execution_options(stream_results=True).execute(query).mappings():
            own = fields.setdefault(row["entity_platform_id"], {})
            own.update(row["fields_json"])
            if qualifies(own, value["options"]):
                found.add(row["entity_platform_id"])
    return found


class Campaign:
    def __init__(self, config, *, center=None, stop=None, spawn=None, facts=qualified_ids):
        self.config = config
        self.store = CampaignState.from_path(config.campaign_state)
        self.center = center or Center(config.api_url)
        self.stop = stop or threading.Event()
        self.spawn = spawn or subprocess.Popen
        self.facts = facts
        self.value = None
        self.child = None
        self.output = ProgressOutput(lambda v: atomic_json(config.status_path, v))

    def save(self):
        self.value["timestamp"] = datetime.now(UTC).isoformat()
        self.store.write(self.value)  # Critical state; display isolation never wraps this write.
        self.output(compact(self.value))

    def reconcile(self):
        self.value["qualified_ids"] = sorted(self.facts(self.value))
        self.value["qualified"] = len(self.value["qualified_ids"])

    def enqueue(self):
        v = self.value
        index = v["index"]
        record = {"index": index, "keyword": v["keywords"][index],
                  "idempotency_key": "campaign:" + digest([self.store.id, index])}
        v["records"].append(record)
        self.save()  # Freeze request key before the HTTP side effect.
        return self.ensure_task(record)

    def ensure_task(self, record):
        if not record.get("task_id"):
            v = self.value
            task = self.center.request("POST", "/collection/tasks", v["params"] | {
                "keywords": [record["keyword"]], "idempotency_key": record["idempotency_key"],
                "execution_target": {"campaign_id": self.store.id,
                    "device_id": v["device_id"], "host_id": v["host_id"]}})
            record["task_id"] = str(task["task_id"])
            if record["task_id"] not in v["task_ids"]:
                v["task_ids"].append(record["task_id"])
            self.save()
        return record

    def child_config(self, record):
        path = self.store.path.parent / f"{self.store.id}-{record['index']}.child.json"
        config = dict(self.value["config"])
        config.pop("campaign_state", None)
        config.update(task_id=record["task_id"], once=True, drain=True,
                      campaign_context=str(self.store.path))
        # A child's progress cannot overwrite the activity owner's state/status.
        config["status_path"] = str(path.with_suffix(".status.json"))
        atomic_json(path, config)
        record.update(config_path=str(path), status_path=config["status_path"],
                      log_path=str(path.with_suffix(".log")))
        return path

    def read_reports(self, record):
        path = Path(record.get("log_path", "/nonexistent"))
        if not path.is_file():
            return
        with path.open("rb") as stream:
            stream.seek(record.get("log_offset", 0))
            payload_bytes = stream.read(8 * 1024 * 1024 + 1)
        if len(payload_bytes) > 8 * 1024 * 1024:
            raise CoreError("CAMPAIGN_REPORT_LIMIT", "technical")
        for line in payload_bytes.decode("utf-8", errors="replace").splitlines():
            try:
                payload = json.loads(line)
            except ValueError:
                continue
            if isinstance(payload, dict) and "reports" in payload:
                record["reports"] = payload["reports"]

    def closed_snapshot(self, record):
        reports = record.get("reports", [])
        if reports:
            # The owned child has exited; its final report supersedes the last polled status.
            self.value["runtime"] = reports[-1] | {
                "phase": "stopped", "pid": record.get("collector_pid"),
                "timestamp": datetime.now(UTC).isoformat(), "summary_source": "child_final_report"}
            self.value.pop("runtime_stale", None)

    def retry_deadline(self, record, task):
        """Respect central availability; no new task, retry epoch or extra budget."""
        if record.get("exit_code", 0) or task["status"] not in {"retry_wait", "pending"}:
            return None
        shards = task.get("shards", [])
        if not shards or not any(s.get("last_error") for s in shards):
            return None
        reports = record.get("reports", [])
        if not reports or any(not r.get("cleanup_ok") or r.get("device_blocked")
                              or r.get("pending_count", 0) for r in reports):
            return None
        deadlines = [datetime.fromisoformat(s["available_at"]).timestamp()
                     for s in shards if s.get("available_at")]
        return max(deadlines, default=time.time())

    def control_task(self, record, operation):
        if record and record.get("task_id"):
            task = self.center.request("GET", "/tasks/" + record["task_id"])
            if task["status"] not in TERMINAL and task["status"] != "paused":
                self.center.request("POST", "/tasks/" + record["task_id"] + ":" + operation, {})
            elif operation == "cancel" and task["status"] == "paused":
                self.center.request("POST", "/tasks/" + record["task_id"] + ":cancel", {})

    def run_child(self, record):
        path = self.child_config(record)
        if record.get("reports"):
            record.setdefault("report_history", []).append(record["reports"])
        record["reports"] = []
        log_path = Path(record["log_path"])
        record["log_offset"] = log_path.stat().st_size if log_path.exists() else 0
        record["started_at"] = time.time()
        with log_path.open("ab") as log:
            self.child = self.spawn([sys.executable, "-m", "xhs_platform.mobile.goods.runner",
                "--config", str(path)], stdout=log, stderr=log, start_new_session=True,
                env=os.environ | {"PYTHONPATH": str(Path(__file__).resolve().parents[3])})
        record["collector_pid"] = self.child.pid
        self.value.update(phase="collecting", current={k: record[k] for k in
                          ("task_id", "keyword", "index")})
        self.save()
        sent = None
        last_save = 0
        started = time.monotonic()
        while self.child.poll() is None:
            intent = self.store.intent()
            operation = "pause" if self.stop.is_set() else intent.get("operation")
            if operation in ("pause", "cancel") and sent != operation:
                self.center.request("POST", "/tasks/" + record["task_id"] + ":" + operation, {})
                sent = operation
            if time.monotonic() - last_save >= 2:
                status = Path(record["status_path"])
                if status.exists():
                    try:
                        value = json.loads(status.read_text())
                        if value.get("pid") == self.child.pid:
                            self.value["runtime"] = value
                    except (OSError, ValueError):
                        self.value["runtime_stale"] = True
                self.save()
                last_save = time.monotonic()
            if time.monotonic() - started > self.value["params"]["max_runtime_seconds"] + 120:
                if not sent:
                    self.center.request("POST", "/tasks/" + record["task_id"] + ":pause", {})
                raise CoreError("CAMPAIGN_CHILD_STOP_UNCONFIRMED", "conflict")
            self.stop.wait(.25) if not self.stop.is_set() else time.sleep(.25)
        task = self.center.request("GET", "/tasks/" + record["task_id"])
        record.update(status=task["status"], exit_code=self.child.returncode, ended_at=time.time())
        self.read_reports(record)
        self.child = None
        return task

    def run(self):
        with self.store.owner():
            self.value = self.store.read()
            v = self.value
            if v["records"] and active_child(v["records"][-1]):
                raise CoreError("CAMPAIGN_CHILD_STILL_ACTIVE", "conflict")
            v.update(pid=os.getpid(), source=source_info())
            v.pop("reconciled_index", None)  # Reconcile facts once on every process restart.
            wait_saved_at = 0
            try:
                while True:
                    intent = self.store.intent()
                    if self.stop.is_set() or intent.get("operation") in ("pause", "cancel"):
                        record = next((r for r in v["records"] if r["index"] == v["index"]), None)
                        self.control_task(record, "cancel" if intent.get("operation") == "cancel" else "pause")
                        v.update(phase="cancelled" if intent.get("operation") == "cancel" else "paused",
                                 control_revision=intent.get("revision"))
                        self.save()
                        return v
                    v["control_revision"] = intent.get("revision")
                    if v.get("reconciled_index") != v["index"]:
                        self.reconcile()
                        v["reconciled_index"] = v["index"]
                    goal = v["options"].get("total_target")
                    if goal and v["qualified"] >= goal:
                        v.update(phase="completed", reason="total_target_reached")
                        self.save()
                        return v
                    if v["index"] >= len(v["keywords"]):
                        v.update(phase="completed", reason="queue_exhausted_target_unmet" if goal else "queue_exhausted")
                        self.save()
                        return v
                    if v.get("cooldown_until", 0) > time.time():
                        v["phase"] = "cooling"
                        if time.monotonic() - wait_saved_at >= 2:
                            self.save()
                            wait_saved_at = time.monotonic()
                        self.stop.wait(min(.25, v["cooldown_until"] - time.time()))
                        continue
                    record = (v["records"][-1] if v["records"] and
                              v["records"][-1]["index"] == v["index"] else self.enqueue())
                    self.ensure_task(record)
                    if self.stop.is_set() or self.store.intent().get("operation") in {"pause", "cancel"}:
                        continue
                    task = self.center.request("GET", "/tasks/" + record["task_id"])
                    if task["status"] == "paused":
                        self.center.request("POST", "/tasks/" + record["task_id"] + ":resume", {"human_cleared": False})
                    elif task["status"] in ("running", "leased"):
                        if active_child(record) or any(
                            datetime.fromisoformat(s["lease_expires_at"]).timestamp() > time.time()
                            for s in task.get("shards", []) if s.get("lease_expires_at")):
                            raise CoreError("CAMPAIGN_TASK_OWNED", "conflict")
                        # Claim performs atomic reap/fencing. Native device/Outbox locks still apply.
                        record["expired_owner_checked"] = True
                    self.read_reports(record)
                    retry_until = self.retry_deadline(record, task)
                    if retry_until and retry_until > time.time():
                        v.update(cooldown_until=retry_until, phase="cooling", wait_reason="original_task_retry")
                        self.save()
                        continue
                    if task["status"] not in TERMINAL:
                        task = self.run_child(record)
                    self.closed_snapshot(record)
                    intent = self.store.intent()
                    if self.stop.is_set() or intent.get("operation") in ("pause", "cancel"):
                        continue
                    retry_until = self.retry_deadline(record, task)
                    if retry_until is not None:
                        record["retry_until"] = retry_until
                        v.update(cooldown_until=retry_until, wait_reason="original_task_retry")
                        self.save()
                        continue
                    reports = record.get("reports", [])
                    if (task["status"] not in ("completed", "partial_completed") or not reports
                            or record.get("exit_code", 0) or any(
                                r.get("last_error") or r.get("device_blocked") or r.get("pending_count", 0)
                                or not r.get("cleanup_ok", False) for r in reports)):
                        v.update(phase="needs_attention", reason="original_task_requires_recovery")
                        self.save()
                        return v
                    record["status"] = task["status"]
                    if not record.get("counted"):
                        record["counted"] = True
                        v["completed_batches"] += 1
                        delay = batch_delay(Timing.model_validate(v["options"].get("pacing", {})),
                                            v["completed_batches"])
                        record["cooldown_seconds"] = delay
                        v["cooldown_until"] = time.time() + delay
                    v["index"] += 1
                    self.save()
            except Exception as exc:  # noqa: BLE001 -- durable sanitized owner boundary
                error = exc if isinstance(exc, CoreError) else CoreError("CAMPAIGN_INTERNAL_ERROR", "technical")
                v.update(phase="needs_attention", last_error=error.json(),
                         child_active=bool(self.child and self.child.poll() is None))
                self.save()
                raise error from None


def main(config):
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    campaign = Campaign(config, stop=stop)
    try:
        result = campaign.run()
        print(json.dumps({"campaign_id": campaign.store.id, "phase": result["phase"],
                          "reason": result.get("reason")}, ensure_ascii=False), flush=True)
    except CoreError as exc:
        print(json.dumps({"error": exc.json()}, ensure_ascii=False), flush=True)
        raise SystemExit(1) from None
    finally:
        campaign.center.close()

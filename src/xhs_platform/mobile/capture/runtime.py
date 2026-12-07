"""Owned passive capture process API. Does not run a商品采集 business loop."""

import argparse
import json
import os
import secrets
import socket
import subprocess
import time
import uuid
from dataclasses import asdict
from pathlib import Path

from .failure import status_error
from .ipc import call
from .models import CaptureError, valid_time
from .proxy import (
    DEFAULT_STATE,
    AdbBackend,
    ProxyLease,
    atomic_json,
    private_directory,
    read_private_json,
)
from .supervisor import Supervisor


class ManagedCapture:
    def __init__(
        self,
        backend,
        *,
        interpreter,
        confdir,
        evidence_root,
        port=18180,
        seconds=600,
        state_directory=DEFAULT_STATE,
    ):
        if type(seconds) is not int or not 1 <= seconds <= 600:
            raise CaptureError("invalid_scope", "validation")
        self.backend = backend
        # Keep the venv entry path: resolving its symlink loses site-packages.
        interpreter = Path(interpreter).absolute()
        if not interpreter.is_file():
            raise CaptureError("interpreter_missing", "validation")
        self.interpreter = str(interpreter)
        self.confdir = private_directory(Path(confdir).resolve(strict=True))
        ca = self.confdir / "mitmproxy-ca.pem"
        if (
            not ca.is_file()
            or ca.is_symlink()
            or (os.name != "nt" and ca.stat().st_mode & 0o077)
            or (self.confdir / "config.yaml").exists()
        ):
            raise CaptureError("existing_private_ca_required", "validation")
        self.evidence_root = private_directory(evidence_root)
        self.port, self.seconds = port, seconds
        state = private_directory(state_directory)
        self.directory = private_directory(state / ("run-" + uuid.uuid4().hex[:12]))
        self.instance_id = str(uuid.uuid4())
        self.control_key = secrets.token_hex(32)
        self.started = False
        self.lease = ProxyLease(backend, port, directory=state)
        self.supervisor = Supervisor(
            self.lease, self._spawn, self._ready, self._invalidate, occupied=self._listening
        )

    def _spawn(self):
        log = self.directory / "sidecar-startup.log"
        fd = os.open(log, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as stream:
            return subprocess.Popen(
                [self.interpreter, "-m", "xhs_platform.mobile.capture.sidecar", str(self.directory)],
                stdout=subprocess.DEVNULL,
                stderr=stream,
            )

    def _listening(self):
        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=0.2):
                return True
        except OSError:
            return False

    def _ready(self):
        path = self.directory / "health.json"
        if not path.exists():
            return False
        state = read_private_json(path)
        if (state.get("instance_id") != self.instance_id or state.get("ready") is not True
                or not self._listening()):
            return False
        if 0 <= time.time() - state["heartbeat_at"] <= 3:
            return True
        try:
            probe = self.call("probe", timeout=0.5)
            return (probe.get("instance_id") == self.instance_id
                    and probe.get("alive") is True and probe.get("healthy") is True)
        except CaptureError:
            return False

    def _invalidate(self):
        atomic_json(self.directory / "closing.json", {"instance_id": self.instance_id})
        # Validity callback checks this durable flag on every request/response/pull.
        if self.supervisor.child and self.supervisor.child.poll() is None:
            try:
                self.call("close", timeout=2)
            except CaptureError:
                pass

    def start(
        self,
        context,
        *,
        allow_proxy=False,
        lease_valid_until=None,
        test_scope=False,
        generation_base=0,
        restore=False,
    ):
        if self.started:
            raise CaptureError("sidecar_already_started", "conflict")
        if lease_valid_until is None and not test_scope:
            raise CaptureError("lease_proof_required", "validation")
        if lease_valid_until is not None and not valid_time(lease_valid_until):
            raise CaptureError("lease_invalid", "validation")
        now = time.time()
        self.scope_deadline = time.monotonic() + self.seconds
        deadline = min(
            now + self.seconds if lease_valid_until is None else lease_valid_until,
            now + self.seconds,
        )
        if deadline <= now:
            raise CaptureError("lease_invalid", "conflict")
        self.started = True
        atomic_json(
            self.directory / "config.json",
            {
                "instance_id": self.instance_id,
                "control_key": self.control_key,
                "context": asdict(context),
                "lease_valid_until": deadline,
                "scope_until": now + self.seconds,
                "evidence_root": str(self.evidence_root),
                "port": self.port,
                "confdir": str(self.confdir),
                "mode": "isolated_test" if test_scope else "collector_events",
            },
        )
        self.supervisor.start(self.instance_id, allow_proxy=allow_proxy)
        try:
            return self.call(
                "begin",
                {
                    "context": asdict(context),
                    "lease_valid_until": deadline,
                    "generation_base": generation_base,
                    "restore": restore,
                },
            )
        except CaptureError as error:
            self.supervisor.primary_error = error.code
            self.stop()
            raise

    def call(self, method, payload=None, *, timeout=5):
        return call(self.directory / "control.sock", method, payload, timeout=timeout,
                    authkey=self.control_key)

    def stop(self):
        self.supervisor.stop()
        return self.supervisor.status()

    def check(self):
        self.supervisor.check()
        record = self.lease.record
        if (
            not record
            or record["phase"] != "active"
            or self.backend.read() != record["owned"]
            or self.backend.reverse(self.port) != f"tcp:{self.port}"
        ):
            self.supervisor.primary_error = "CAPTURE_RESOURCE_CHANGED"
            self.stop()
            raise CaptureError("resource_changed", "conflict")


def main():
    parser = argparse.ArgumentParser(
        description="Owned passive capture; no App动作 or catalog writes"
    )
    parser.add_argument("--adb", required=True)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--recover-only", action="store_true")
    args = parser.parse_args()
    if not args.recover_only:
        parser.error("Use the ManagedCapture Python API with explicit Context and proxy opt-in")
    try:
        backend = AdbBackend(args.adb, args.serial)
        lease = ProxyLease(backend, 18180)
        lease.acquire()
        result = {"proxy_restored": lease.recover()}
        lease.close()
        print(json.dumps(result))
        return 0
    except CaptureError as error:
        print(json.dumps({"error": error.public()}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())


def wait_active(manager, deadline, *, check, cancel):
    """Wait for actual first-page delivery without sending more UI actions."""
    from xhs_platform.contracts.core import CoreError
    while True:
        check()
        status = manager.call("status", {})
        if status.get("last_error"):
            raise status_error(status)
        if status.get("session_ready") is True:
            return status
        if "session_ready" not in status:
            raise CoreError("CAPTURE_STATUS_INVALID", "technical")
        left = deadline - time.monotonic()
        if left <= 0:
            raise CoreError("CAPTURE_ACTIVATION_TIMEOUT", "technical", retryable=True)
        cancel.wait(min(.2, left))

"""A binding owns one physical Android boot and one killable SDK process."""
from xhs_platform.core import filelock as fcntl
import hashlib
import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from .audit import stage
from .protocol import Deadline, MobileError

DEFAULT_ADB = "/Applications/MuMuPlayer.app/Contents/MacOS/MuMuEmulator.app/Contents/MacOS/tools/adb"
LOCK_ROOT = Path.home() / ".cache/xhs-platform/mobile-locks"


def adb(adb_path, args, deadline):
    """No shell interpolation, no global reconnect, no unbounded subprocess."""
    deadline.remaining()
    proc = subprocess.Popen([adb_path, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            start_new_session=os.name != "nt")
    try:
        while True:
            try:
                out, _ = proc.communicate(timeout=min(.05, deadline.remaining()))
                break
            except subprocess.TimeoutExpired:
                pass
    except MobileError:
        if os.name == "nt":
            proc.kill()
        else:
            os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate(timeout=2)
        raise
    if proc.returncode:
        raise MobileError("TRANSPORT_FAILED", "Target ADB command failed", "device")
    return out.decode("utf-8", "replace").strip()


class SDKProcess:
    """Only the pipe reader uses a thread; all device operations live in the child."""
    def __init__(self, serial, adb_path, deadline, lock_fd=None, command=None, native_only=False):
        self.events = queue.Queue()
        self.sent = False
        self.cleanup_ms = 0
        self.proc = subprocess.Popen(command or [
            sys.executable, "-u", "-m", "xhs_platform.mobile.device.worker", serial, adb_path,
            *(["--native"] if native_only else []),
        ], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, bufsize=1, start_new_session=os.name != "nt",
            pass_fds=(lock_fd,) if lock_fd is not None and os.name != "nt" else ())
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        try:
            ready = self._receive(deadline)
            if not ready.get("ready"):
                raise MobileError("UI_SERVICE_UNAVAILABLE", "UI service initialization failed", "device")
        except BaseException:
            if not self.stop():
                error = MobileError('EXECUTOR_STOP_FAILED', 'Executor cleanup failed; keep device occupied', 'control')
                error.executor = self
                raise error from None
            raise

    def _read(self):
        try:
            for line in self.proc.stdout:
                if len(line) > 32 * 1024 * 1024:
                    break
                self.events.put(json.loads(line))
        except (ValueError, OSError):
            pass
        finally:
            self.events.put({"error": {"code": "TRANSPORT_FAILED",
                                     "message": "Device executor exited", "category": "device"}})

    def _receive(self, deadline):
        while True:
            try:
                return self.events.get(timeout=min(.05, deadline.remaining()))
            except queue.Empty:
                pass

    def call(self, op, params, deadline):
        self.sent = False
        deadline.remaining()
        rpc_id = uuid.uuid4().hex
        stage('rpc.send', rpc_id=rpc_id, op=op, left=deadline.started + deadline.seconds - time.monotonic())
        try:
            self.proc.stdin.write(json.dumps({"op": op, "params": params, "rpc_id": rpc_id,
                                             "deadline": deadline.started + deadline.seconds}) + "\n")
            self.proc.stdin.flush()
            while True:
                event = self._receive(deadline)
                if event.get("event") == "dispatch":
                    self.sent = True
                    stage('rpc.dispatch', rpc_id=rpc_id, op=op)
                    continue
                if "error" in event:
                    e = event["error"]
                    raise MobileError(e["code"], e["message"], e.get("category", "technical"),
                                      details=e.get("details"))
                stage('rpc.return', rpc_id=rpc_id, op=op)
                return event['data']
        except MobileError as exc:
            stage('rpc.error', rpc_id=rpc_id, op=op, code=exc.code, left=deadline.started + deadline.seconds - time.monotonic())
            raise
        except KeyboardInterrupt as exc:
            raise MobileError('ACTION_CANCELLED', 'Caller interrupted the action', 'control') from exc
        except (BrokenPipeError, OSError, KeyError) as exc:
            raise MobileError("TRANSPORT_FAILED", "Device executor unavailable", "device") from exc

    def stop(self, *, graceful=False):
        if graceful and self.proc.poll() is None:
            try:
                # An idle owned worker closes its own streamed Android UI server
                # and waits for it to leave before the replacement can attach.
                self.call("executor.shutdown", {}, Deadline(2))
            except MobileError:
                pass  # Unresponsive worker is still killed and reaped below.
        stage('executor.stop')
        started = time.monotonic()
        if self.proc.poll() is None:
            try:
                if os.name == "nt":
                    self.proc.kill()
                else:
                    os.killpg(self.proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                # macOS may reject killpg after the child has already exited.
                # Reap only our child; a still-live executor returns False below.
                pass
        try:
            self.proc.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            self.cleanup_ms = int((time.monotonic() - started) * 1000)
            return False
        for stream in (self.proc.stdin, self.proc.stdout):
            if stream:
                stream.close()
        self.reader.join(timeout=.2)
        self.cleanup_ms = int((time.monotonic() - started) * 1000)
        return True


class DeviceSession:
    def __init__(self, device_id, serial, *, adb_path=DEFAULT_ADB, lock_root=LOCK_ROOT,
                 evidence_root=None):
        self.device_id, self.serial, self.adb_path = device_id, serial, str(adb_path)
        self.lock_root = Path(lock_root)
        self.evidence_root = Path(evidence_root or "data/evidence/mobile").resolve()
        self.binding_id = None
        self.identity = None
        self.sdk = None
        self.lock = None
        self.quarantined = False
        self.last_observation = None
        self.guard = threading.Lock()
        self.last_failure = None
        self.lifecycle_dispatched = False

    def list_devices(self, deadline=None):
        text = adb(self.adb_path, ["devices"], deadline or Deadline())
        return [{"serial": bits[0], "state": bits[1]}
                for line in text.splitlines()[1:] if len(bits := line.split()) == 2]

    def status(self, deadline=None):
        found = next((d for d in self.list_devices(deadline) if d["serial"] == self.serial), None)
        return {"device_id": self.device_id, "serial": self.serial,
                "adb_state": found["state"] if found else "not_found",
                "sdk_state": "connected" if self.sdk and not self.quarantined else "not_probed",
                "binding_id": self.binding_id, "quarantined": self.quarantined}

    def connect(self, *, timeout=20, cancel=None, reconcile=False):
        deadline = Deadline(timeout, cancel)
        if not self.device_id or not self.serial:
            raise MobileError("DEVICE_TARGET_REQUIRED", "device_id and serial are required", "validation")
        if reconcile and self.quarantined and (self.lock or self.sdk):  # noqa: SIM102 -- explicit cleanup boundary
            # A timed-out executor has been killed, but this session still owns
            # the lock. Release it with the quarantine marker intact before
            # reconnecting for the required read-only observation.
            if not self.close():
                raise MobileError("EXECUTOR_STOP_FAILED", "Executor cleanup failed; keep device occupied", "control")
        if self.lock or self.sdk:
            raise MobileError("DEVICE_BUSY", "This binding is already connected", "conflict")
        state = self.status(deadline)["adb_state"]
        codes = {"not_found": "DEVICE_NOT_FOUND", "offline": "DEVICE_OFFLINE",
                 "unauthorized": "DEVICE_UNAUTHORIZED"}
        if state == "not_found" and re.fullmatch(r"(?:127\.0\.0\.1|localhost):[0-9]{1,5}", self.serial):
            adb(self.adb_path, ['connect', self.serial], deadline)
            state = self.status(deadline)['adb_state']
        if state != "device":
            raise MobileError(codes.get(state, "DEVICE_OFFLINE"), "Explicit target is not ready", "device")
        boot = adb(self.adb_path, ["-s", self.serial, "shell", "cat",
                   "/proc/sys/kernel/random/boot_id"], deadline)
        if not boot or len(boot) > 100:
            raise MobileError("DEVICE_IDENTITY_MISMATCH", "Cannot verify Android boot identity", "device")
        self.identity = boot
        self.lock_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        key = hashlib.sha256(boot.encode()).hexdigest()
        lock = (self.lock_root / f"{key}.lock").open("a+")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            lock.close()
            raise MobileError("DEVICE_BUSY", "Physical device already has an owner", "conflict") from exc
        self.lock = lock
        try:
            lock.seek(0)
            previous = lock.read()
            if previous and not reconcile:
                raise MobileError("ACTION_OUTCOME_UNKNOWN", "Previous binding was interrupted; explicitly reconcile",
                                  "control")
            self._mark("active")
            self.sdk = SDKProcess(self.serial, self.adb_path, deadline, self.lock.fileno())
            self.binding_id = uuid.uuid4().hex
            self.quarantined = bool(previous)
            if previous:
                # A fresh read is mandatory before an explicit reconciliation clears quarantine.
                from .observation import make_observation
                raw = self.sdk.call("observe", {"identity": boot, "screenshot": False}, deadline)
                observed = make_observation(raw, self.binding_id, self.evidence_root, deadline)
                if not observed['consistent'] or observed['ui_error']:
                    raise MobileError('OBSERVATION_INCONSISTENT', 'Reconciliation needs a readable stable page',
                                      'observation')
                self.last_observation = observed
                self.quarantined = False
            deadline.remaining()
        except BaseException as exc:
            if getattr(exc, 'executor', None) is not None:
                self.sdk = exc.executor
                self.quarantined = True
                self._mark('quarantined')
                raise
            if self.sdk:
                if not self.sdk.stop():
                    self.quarantined = True
                    self._mark("quarantined")
                    raise MobileError("EXECUTOR_STOP_FAILED", "Executor still owns the device", "control") from exc
                self.sdk = None
            if not previous:
                self._mark("")
            else:
                self.quarantined = True
                self._mark("quarantined")
            self._unlock()
            raise
        return {'device_id': self.device_id, 'serial': self.serial, 'adb_state': 'device',
                'sdk_state': 'connected', 'binding_id': self.binding_id, 'quarantined': False}

    def _mark(self, state):
        if self.lock:
            self.lock.seek(0)
            self.lock.truncate()
            self.lock.write(state)
            self.lock.flush()
            os.fsync(self.lock.fileno())

    def _unlock(self):
        if self.lock:
            fcntl.flock(self.lock, fcntl.LOCK_UN)
            self.lock.close()
            self.lock = None

    def rpc(self, op, params, deadline):
        if not self.sdk:
            raise MobileError("UI_SERVICE_UNAVAILABLE", "Connect explicit device first", "device")
        if self.quarantined:
            raise MobileError("ACTION_OUTCOME_UNKNOWN", "Binding needs explicit reconciliation", "control")
        try:
            result = self.sdk.call(op, {**params, "identity": self.identity}, deadline)
            self.last_failure = None
            return result
        except MobileError as exc:
            self.last_failure = {"op": op, "dispatched": bool(self.sdk.sent)}
            if exc.category in ("validation", "action", "risk", "observation") and not self.sdk.sent:
                self.last_observation = None
                raise
            self.quarantined = True
            self.last_observation = None
            self._mark("quarantined")
            self.sdk.stop()
            if exc.code == "DEVICE_IDENTITY_MISMATCH":
                self.binding_id = None
            raise

    def native_lifecycle(self, op, deadline):
        """Fixed-package lifecycle under the existing guard and physical lock."""
        if op not in {"app.stop", "app.launch"} or not self.lock or not self.identity:
            raise MobileError("DEVICE_TARGET_REQUIRED", "Current device ownership required", "validation")
        pure_read = (self.last_failure and self.last_failure["op"] in {"observe", "probe"}
                     and not self.last_failure["dispatched"])
        if self.quarantined and not pure_read:
            raise MobileError("ACTION_OUTCOME_UNKNOWN", "Unresolved dispatched action", "control")
        if self.sdk and not self.sdk.stop(graceful=True):
            raise MobileError("EXECUTOR_STOP_FAILED", "Old executor is still active", "control")
        self.sdk = None
        try:
            self.sdk = SDKProcess(self.serial, self.adb_path, deadline, self.lock.fileno(),
                                  native_only=True)
            result = self.sdk.call(op, {"identity": self.identity}, deadline)
            self.lifecycle_dispatched = self.sdk.sent
        except MobileError as exc:
            if getattr(exc, "executor", None):
                self.sdk = exc.executor
            self.lifecycle_dispatched = bool(self.sdk and self.sdk.sent)
            self.last_failure = {"op": op, "dispatched": self.lifecycle_dispatched}
            self.quarantined = True
            self._mark("quarantined")
            raise
        finally:
            if self.sdk and not self.sdk.stop():
                self.quarantined = True
                self._mark("quarantined")
                raise MobileError("EXECUTOR_STOP_FAILED", "Native executor is still active", "control")
        self.last_observation = None
        if op == "app.stop":
            self.quarantined = False
            self.last_failure = None
            self._mark("active")
        if op == "app.launch":
            # New SDK only after the App was restarted; never replay a failed UI RPC.
            from .observation import make_observation
            try:
                self.sdk = SDKProcess(self.serial, self.adb_path, deadline, self.lock.fileno())
                self.binding_id = uuid.uuid4().hex
                while True:
                    from xhs_platform.mobile.page_detection import detect
                    try:
                        raw = self.sdk.call("observe", {"identity": self.identity, "screenshot": False}, deadline)
                        observed = make_observation(raw, self.binding_id, self.evidence_root, deadline)
                    except MobileError as exc:
                        # Startup focus can change between read snapshots. Poll only reads;
                        # never replay the already acknowledged launch command.
                        if exc.code not in {"OBSERVATION_INCONSISTENT", "SCREEN_UNAVAILABLE"}:
                            raise
                    else:
                        if (observed["consistent"] and not observed["ui_error"]
                                and observed["after"].get("package") == "com.xingin.xhs"
                                and detect(observed)["page_type"] != "unknown"):
                            break
                    if deadline.cancel is not None:
                        deadline.cancel.wait(min(.2, deadline.remaining()))
                    else:
                        time.sleep(min(.2, deadline.remaining()))
                self.last_observation = observed
                self.last_failure = None
                self.quarantined = False
                self._mark("active")
                result["observation"] = observed
            except BaseException as exc:
                if getattr(exc, "executor", None):
                    self.sdk = exc.executor
                self.last_failure = {"op": op, "dispatched": self.lifecycle_dispatched}
                self.quarantined = True
                self._mark("quarantined")
                raise
        return result

    def observe(self, deadline=None, *, screenshot=False):
        from .observation import make_observation
        deadline = deadline or Deadline()
        raw = self.rpc('observe', {'screenshot': screenshot}, deadline)
        observation = make_observation(raw, self.binding_id, self.evidence_root, deadline)
        self.last_observation = observation
        return observation

    def close(self):
        if self.sdk and not self.sdk.stop(graceful=not self.quarantined):
            self.quarantined = True
            self._mark("quarantined")
            return False
        self.sdk = None
        if not self.quarantined:
            self._mark("")
        self._unlock()
        self.binding_id = None
        return True

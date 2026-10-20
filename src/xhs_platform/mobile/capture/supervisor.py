"""Own a child object, invalidate before restoration, never kill stale PIDs."""

import subprocess
import time

from .models import CaptureError


class Supervisor:
    def __init__(self, lease, spawn, ready, invalidate, *, occupied, timeout=20):
        self.lease, self.spawn, self.ready = lease, spawn, ready
        self.invalidate, self.occupied, self.timeout = invalidate, occupied, timeout
        self.child = None
        self.primary_error = self.recovery_error = None
        self.restored = False
        self.recovery_errors = []

    def start(self, instance, *, allow_proxy=False):
        if allow_proxy is not True:
            raise CaptureError("proxy_opt_in_required", "validation")
        if self.child and self.child.poll() is None:
            raise CaptureError("sidecar_already_started", "conflict")
        self.child = None
        self.primary_error = self.recovery_error = None
        self.restored = False
        self.recovery_errors = []
        try:
            self.lease.record = None
            self.lease.acquire(self.invalidate)
            self.lease.prepare(instance)
            if self.occupied():
                raise CaptureError("port_busy", "conflict")
            self.child = self.spawn()
            deadline = time.monotonic() + self.timeout
            while time.monotonic() < deadline:
                if self.child.poll() is not None:
                    raise CaptureError("sidecar_start_failed")
                if self.ready():
                    self.lease.activate()
                    return
                time.sleep(0.1)
            raise CaptureError("sidecar_start_timeout")
        except BaseException as error:
            self.primary_error = (
                error.code if isinstance(error, CaptureError) else "CAPTURE_RUNTIME_FAILED"
            )
            self.stop()
            raise

    def check(self):
        if not self.child or self.child.poll() is not None or not self.ready():
            self.primary_error = "CAPTURE_SIDECAR_UNAVAILABLE"
            self.stop()
            raise CaptureError("sidecar_unavailable")

    def stop(self):
        errors = []
        try:
            self.invalidate()
        except (CaptureError, OSError) as exc:
            errors.append(exc.code if isinstance(exc, CaptureError) else "CAPTURE_INVALIDATE_FAILED")
        try:
            recovered = self.lease.recover()
            self.restored = bool(self.lease.record and recovered)
        except (CaptureError, OSError) as exc:
            errors.append(exc.code if isinstance(exc, CaptureError) else "CAPTURE_RESTORE_WRITE_FAILED")
        finally:
            try:
                if self.child and self.child.poll() is None:
                    self.child.terminate()
                    self.child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                errors.append("CAPTURE_STOP_TIMEOUT")
            except OSError:
                errors.append("CAPTURE_STOP_FAILED")
            finally:
                # A live executor still owns the resource, even after proxy restoration.
                if not self.child or self.child.poll() is not None:
                    self.lease.close()
        self.recovery_errors = errors
        self.recovery_error = errors[-1] if errors else None
        if errors:
            raise CaptureError(self.recovery_error.removeprefix("CAPTURE_"))

    def status(self):
        return {
            "sidecar_alive": bool(self.child and self.child.poll() is None),
            "proxy_restored": self.restored,
            "primary_error": self.primary_error,
            "recovery_error": self.recovery_error,
            "recovery_errors": getattr(self,"recovery_errors",[]),
        }

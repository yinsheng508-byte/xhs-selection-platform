"""Presentation failures do not control the lifetime of a healthy collector."""

import copy
import threading
from datetime import UTC, datetime


class ProgressOutput:
    def __init__(self, write=None, *, critical=()):
        self.write = write or (lambda value: None)
        self.critical = critical
        self.lock = threading.RLock()
        self.write_lock = threading.RLock()
        self.last_success = None
        self.last_success_at = None
        self.failures = 0
        self.last_error = None

    def __call__(self, value):
        # Serialize output writers, but never hold the metadata lock during I/O.
        # Heartbeat/control readers can inspect the last completed write immediately.
        with self.write_lock:
            try:
                self.write(copy.deepcopy(value))
            except self.critical:
                raise
            except Exception as exc:  # noqa: BLE001 -- presentation only; never wrap business persistence
                with self.lock:
                    self.failures += 1
                    self.last_error = type(exc).__name__
                return False
            with self.lock:
                self.last_success = copy.deepcopy(value)
                self.last_success_at = datetime.now(UTC).isoformat()
                self.last_error = None
            return True

    def status(self):
        with self.lock:
            return {'failures':self.failures, 'last_error_type':self.last_error,
                    'last_success_at':self.last_success_at, 'stale':bool(self.last_error)}

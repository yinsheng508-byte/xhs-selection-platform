"""Reject two configured slots targeting the same Android boot."""

import threading

from xhs_platform.contracts.core import CoreError


class Identities:
    def __init__(self):
        self.mutex = threading.Lock()
        self.boots = {}

    def bind(self, device_id, boot):
        if not boot:
            raise CoreError("DEVICE_IDENTITY_MISMATCH", "conflict")
        with self.mutex:
            if any(key != device_id and value == boot for key, value in self.boots.items()):
                raise CoreError("DEVICE_ALIAS_CONFLICT", "conflict")
            # A new boot requires resource/journal reconciliation by the caller first.
            old = self.boots.get(device_id)
            if old is not None and old != boot:
                raise CoreError("DEVICE_IDENTITY_MISMATCH", "conflict")
            self.boots[device_id] = boot

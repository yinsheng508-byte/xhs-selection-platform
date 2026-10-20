"""Local G01 results; intentionally independent of Core's evolving C1 contracts."""
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime


class MobileError(Exception):
    def __init__(self, code, message, category="technical", *, retryable=False, details=None):
        super().__init__(message)
        self.code, self.message, self.category = code, message, category
        self.retryable = retryable
        self.details = details

    def payload(self):
        return {**({"details": self.details} if self.details else {}), "code": self.code, "message": self.message, "category": self.category,
                "retryable": self.retryable,
                "suggested_action": "Read device/page state before issuing another action"}


@dataclass
class Deadline:
    seconds: float = 10
    cancel: object = None
    started: float = field(default_factory=time.monotonic)

    def remaining(self):
        if self.cancel is not None and self.cancel.is_set():
            raise MobileError("ACTION_CANCELLED", "Action cancelled", "control")
        left = self.started + self.seconds - time.monotonic()
        if left <= 0:
            raise MobileError("ACTION_TIMEOUT", "Action deadline exceeded", "timeout")
        return left


@dataclass
class ActionResult:
    action: str
    device_id: str
    binding_id: str | None
    context: dict = field(default_factory=dict)
    action_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    contract_version: str = "g01-1.0"
    ok: bool = False
    started_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    finished_at: str | None = None
    elapsed_ms: int = 0
    cleanup_elapsed_ms: int = 0
    effect_state: str = "not_dispatched"
    postcondition: str = "not_requested"
    observation_id: str | None = None
    data: dict = field(default_factory=dict)
    error: dict | None = None

    def to_dict(self):
        return asdict(self)

"""Persist only access outcome/cooldown, never cookies or response contents."""

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4


class AccessState:
    def __init__(self, path):
        self.path = Path(path)

    def read(self):
        if not self.path.exists():
            return {}
        return json.loads(self.path.read_text())

    @property
    def hold_path(self):
        return self.path.with_suffix(".hold.json")

    def user_held(self):
        return self.hold_path.exists() and json.loads(self.hold_path.read_text()).get("held", False)

    def hold(self, enabled=True):
        # Independent file: clearing a user hold never clears a platform restriction.
        self.hold_path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.hold_path.with_suffix("." + uuid4().hex + ".tmp")
        fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as out:
            json.dump({"held": bool(enabled), "updated_at": datetime.now(UTC).isoformat()}, out)
        os.replace(temp, self.hold_path)

    def write(self, code, *, seconds=None):
        now = datetime.now(UTC)
        value = {
            "code": code,
            "updated_at": now.isoformat(),
            "blocked": seconds is None,
            "retry_at": (now + timedelta(seconds=seconds)).isoformat()
            if seconds is not None
            else None,
        }
        self._save(value)

    def _save(self, value):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_name(self.path.name + "." + uuid4().hex + ".tmp")
        fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as out:
            json.dump(value, out)
        os.replace(temp, self.path)

    def cooldown_461(self, incident):
        """Allow three cold recoveries until twenty distinct facts prove stability.

        The header callback and persisted result share one attempt/incident.
        Repeated notification must not consume another recovery or extend it.
        Existing hard restrictions are never softened by this helper.
        """
        value = self.read()
        previous = value.get("http_461", {})
        if previous.get("incident") == incident or value.get("blocked"):
            return value
        count = previous.get("recoveries", 0) + 1
        now = datetime.now(UTC)
        value = {
            "code": "MONITOR_ACCESS_BLOCKED", "updated_at": now.isoformat(),
            "blocked": count > 3,
            "retry_at": (now + timedelta(seconds=30)).isoformat() if count <= 3 else None,
            "http_461": {"incident": incident, "recoveries": count, "successes": 0},
        }
        self._save(value)
        return value

    def recovered_fact(self, observation):
        value = self.read()
        recovery = value.get("http_461")
        if (not recovery or self.outcome()
                or observation in recovery.get("observations", [])):
            return
        recovery.setdefault("observations", []).append(observation)
        recovery["successes"] = len(recovery["observations"])
        if recovery["successes"] >= 20:
            del value["http_461"]
        self._save(value)

    def outcome(self):
        if self.user_held():
            return {"status": "user_hold", "error_code": "MONITOR_USER_HOLD",
                    "requires_attention": True}
        value = self.read()
        if value.get("blocked"):
            return {
                "status": "access_paused",
                "error_code": value["code"],
                "requires_attention": True,
            }
        if value.get("retry_at") and datetime.fromisoformat(value["retry_at"]) > datetime.now(UTC):
            return {
                "status": "cooldown",
                "retry_at": value["retry_at"],
                "error_code": value["code"],
            }
        return None

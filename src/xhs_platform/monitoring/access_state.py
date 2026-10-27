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
        """Soft-risk cooldown with growing backoff and unlimited retries.

        A 461 / session-restricted signal is a soft block (cold-start or
        session aging), not a permanent ban. It must cool down and retry —
        never write ``blocked=True`` — otherwise a single aged session parks
        the whole collection forever. Twenty distinct successful facts reset
        the recovery counter.
        """
        return self.cooldown_soft_risk("MONITOR_ACCESS_BLOCKED", incident, (60, 120, 300, 600, 1200))

    def cooldown_soft_risk(self, code, incident, backoff=(60, 120, 300, 600, 1200)):
        value = self.read()
        previous = value.get("soft_risk", {})
        if previous.get("incident") == incident or value.get("blocked"):
            return value
        count = previous.get("recoveries", 0) + 1
        wait = backoff[min(count - 1, len(backoff) - 1)]
        now = datetime.now(UTC)
        value = {
            "code": code, "updated_at": now.isoformat(),
            "blocked": False,
            "retry_at": (now + timedelta(seconds=wait)).isoformat(),
            "soft_risk": {"incident": incident, "recoveries": count, "successes": 0},
        }
        self._save(value)
        return value

    def recovered_fact(self, observation, *, object_key=None):
        value = self.read()
        recovery = value.get("soft_risk") or value.get("http_461")
        if (not recovery or self.outcome()
                or (object_key or observation) in recovery.get("objects", [])):
            return
        recovery.setdefault("objects", []).append(object_key or observation)
        recovery.setdefault("observations", []).append(observation)
        recovery["successes"] = len(recovery["objects"])
        if recovery["successes"] >= 20:
            value.pop("soft_risk", None)
            value.pop("http_461", None)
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

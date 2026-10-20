"""Persist budgets before dispatch; pause/restart never silently grants new work."""

import time

from pydantic import BaseModel, ConfigDict, Field, model_validator

from xhs_platform.contracts.core import CoreError


class Limits(BaseModel):
    model_config = ConfigDict(extra="ignore")
    target: int = Field(default=200, ge=1, le=10000, strict=True)
    max_runtime_seconds: int = Field(default=3600, ge=1, le=3600, strict=True)
    max_operations: int = Field(default=2000, ge=1, le=100000, strict=True)
    max_swipes: int = Field(default=1000, ge=1, le=100000, strict=True)

    @model_validator(mode="after")
    def consistent(self):
        if self.max_swipes > self.max_operations:
            raise ValueError("Swipe budget exceeds total operations")
        return self


class Budget:
    def __init__(self, state, limits, save, *, monotonic=time.monotonic, wall=time.time):
        self.limits, self.save, self.monotonic, self.wall = limits, save, monotonic, wall
        self.data = state.setdefault("budget", {"elapsed": 0.0, "operations": 0, "swipes": 0})
        if self.data.get("active_wall") is not None:
            # Charge an uncheckpointed crash interval conservatively; explicit pause clears active_wall.
            self.data["elapsed"] += max(0.0, wall() - self.data["active_wall"])
        self.last = monotonic()
        self.tick()
        self.save()

    def tick(self):
        now = self.monotonic()
        self.data["elapsed"] += max(0.0, now - self.last)
        self.last = now
        self.data["active_wall"] = self.wall()

    def remaining_seconds(self):
        self.tick()
        return max(0.0, self.limits.max_runtime_seconds - self.data["elapsed"])

    def before(self, action):
        if self.remaining_seconds() <= 0:
            raise CoreError("TIME_BUDGET", "business")
        if self.data["operations"] >= self.limits.max_operations:
            raise CoreError("OPERATION_BUDGET", "business")
        if action == "app.swipe" and self.data["swipes"] >= self.limits.max_swipes:
            raise CoreError("SWIPE_BUDGET", "business")
        self.data["operations"] += 1
        self.data["swipes"] += int(action == "app.swipe")
        self.save()

    def pause(self):
        self.tick()
        self.data["active_wall"] = None
        self.save()

"""Bounded jitter, sampled once after an action; polling never extends a gap."""

import random
import time

from pydantic import BaseModel, ConfigDict, model_validator

from xhs_platform.mobile.goods.navigation import Actions


class Timing(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    action: tuple[float, float] = (2, 2.5)
    swipe: tuple[float, float] = (4, 5)
    back: tuple[float, float] = (3, 4)
    between: tuple[float, float] = (3, 10)
    extra: tuple[float, float] = (8, 12)

    @model_validator(mode="after")
    def bounds(self):
        for name in type(self).model_fields:
            low, high = getattr(self, name)
            if not 0 <= low <= high <= 3600:
                raise ValueError("Invalid wait interval")
        return self


MUTATIONS = {"app.open", "app.foreground", "app.launch", "app.stop", "app.shop", "app.goods",
             "app.tap", "app.input", "app.back", "app.swipe", "popup.dismiss"}


def sample(bounds, draw):
    low, high = bounds
    return low + (high - low) * draw


def batch_delay(timing, completed, *, rng=random.random):
    # One quantile per completed batch; the explicit tenth-batch rest is additive.
    draw = rng()
    return sample(timing.between, draw) + (sample(timing.extra, draw) if completed % 10 == 0 else 0)


class Pacer:
    def __init__(self, timing, *, clock=time.monotonic, sleep=time.sleep, rng=random.random):
        self.timing, self.clock, self.sleep, self.rng = timing, clock, sleep, rng
        self.action_due = self.swipe_due = 0
        self.samples = self.waited = 0
        self.last_sample = None

    def after(self, name):
        if name not in MUTATIONS:
            return
        now, draw = self.clock(), self.rng()
        self.samples += 1
        action = sample(self.timing.back if name == "app.back" else self.timing.action, draw)
        self.action_due = now + action
        swipe = None
        if name == "app.swipe":
            swipe = sample(self.timing.swipe, draw)
            self.swipe_due = now + swipe
        self.last_sample = {"action": name, "action_seconds": action, "swipe_seconds": swipe}

    def wait(self, name, check, cancel=None):
        deadline = max(self.action_due, self.swipe_due if name == "app.swipe" else 0)
        start = self.clock()
        while True:
            check()
            remaining = deadline - self.clock()
            if remaining <= 0:
                break
            if cancel is not None:
                cancel.wait(min(.25, remaining))
            else:
                self.sleep(min(.25, remaining))
        self.waited += max(0, self.clock() - start)
        check()

    def snapshot(self):
        return {"samples": self.samples, "waited_seconds": self.waited,
                "last_sample": self.last_sample}


def actions_class(timing):
    class PacedActions(Actions):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.pacer = Pacer(timing)

        def step(self, name, **params):
            def check():
                if self.lease:
                    self.lease.check()
                reserve = 22 if name in ("device.connect", "app.open", "app.foreground",
                                          "app.launch", "app.shop", "app.goods") else 12
                if self.budget and self.budget.remaining_seconds() < reserve:
                    from xhs_platform.contracts.core import CoreError
                    raise CoreError("TIME_BUDGET", "business")
            self.pacer.wait(name, check, self.lease.cancel if self.lease else None)
            try:
                return super().step(name, **params)
            finally:
                self.pacer.after(name)
    return PacedActions

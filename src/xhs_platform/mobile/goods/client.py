"""Thin center client. No platform requests or database connections."""

import threading
import time
from uuid import uuid4

import httpx

from xhs_platform.contracts.core import CoreError


class Center:
    def __init__(self, base_url, *, transport=None):
        self.http = httpx.Client(base_url=base_url, trust_env=False, timeout=8, transport=transport)

    def request(self, method, path, body=None):
        try:
            response = self.http.request(method, "/api/v1" + path, json=body)
            value = response.json()
        except (httpx.HTTPError, ValueError):
            raise CoreError("API_UNAVAILABLE", "technical", retryable=True) from None
        if response.status_code >= 400:
            error = value.get("error", {})
            raise CoreError(
                error.get("code", "API_UNAVAILABLE"),
                error.get("category", "technical"),
                retryable=error.get("retryable", False),
            )
        return value

    def close(self):
        self.http.close()


class Lease:
    """Independent renewal and task control polling while a bounded UI action runs."""

    def __init__(self, center, agent_id, shard, stop=None):
        self.center, self.agent_id, self.shard = center, str(agent_id), shard
        self.cancel = threading.Event()
        self.global_stop = stop or threading.Event()
        self.reason = None
        self.deadline = time.time() + 50
        self.closed = threading.Event()
        self.thread = None
        self._capture_lock = threading.RLock()
        self._capture = None
        self._capture_epoch = 0
        self.capture_error = None

    @property
    def on_renew(self):
        with self._capture_lock:
            return self._capture

    @on_renew.setter
    def on_renew(self, callback):
        with self._capture_lock:
            self._capture_epoch += 1
            self._capture = callback
            self.capture_error = None

    def _notify_capture(self):
        with self._capture_lock:
            callback, epoch = self._capture, self._capture_epoch
            failed = self.capture_error
        if callback is None or failed:
            return
        try:
            callback(self.deadline)
        except Exception as exc:  # noqa: BLE001 -- only the current capture may fail
            with self._capture_lock:
                if epoch == self._capture_epoch:
                    code = getattr(exc, "code", "CAPTURE_RENEW_FAILED")
                    self.capture_error = CoreError(code, "technical", retryable=True)

    @property
    def auth(self):
        return {"agent_id": self.agent_id, "lease_token": self.shard["lease_token"]}

    def action(self, name, **payload):
        return self.center.request(
            "POST",
            "/shards/" + str(self.shard["id"]) + "/" + name,
            self.auth | {"operation_key": str(uuid4())} | payload,
        )

    def check(self, *, capture=True):
        if self.global_stop.is_set() and not self.reason:
            self.reason = "shutdown"
            self.cancel.set()
        if time.time() >= self.deadline and not self.reason:
            self.reason = "lease_lost"
            self.cancel.set()
        if self.cancel.is_set():
            raise CoreError(self.reason or "lease_lost", "conflict")
        if capture and self.capture_error:
            raise self.capture_error

    def poll(self):
        task = self.center.request("GET", "/tasks/" + str(self.shard["task_id"]))
        live = next(s for s in task["shards"] if str(s["id"]) == str(self.shard["id"]))
        if (
            live["status"] not in ("leased", "running")
            or str(live.get("lease_owner")) != self.agent_id
        ):
            self.reason = (
                "user_" + live["status"]
                if live["status"] in ("paused", "cancelled")
                else "lease_lost"
            )
            self.cancel.set()
        elif live["attempt_sequence"] != self.shard["attempt_sequence"]:
            self.reason = "lease_lost"
            self.cancel.set()
        return live

    def _run(self):
        renewal = time.monotonic() + 15
        while not self.closed.wait(2):
            try:
                self.check(capture=False)
                self.poll()
                if self.cancel.is_set():
                    break
                if time.monotonic() >= renewal:
                    started = time.time()
                    self.action("renew")
                    self.deadline = started + 50
                    renewal = time.monotonic() + 15
                    self._notify_capture()
            except CoreError as exc:
                # A transport failure does not grant more lease time.
                if exc.error.category != "technical" or time.time() >= self.deadline:
                    self.reason = "lease_lost"
                    self.cancel.set()
                    break
            except Exception:  # noqa: BLE001 -- a renewal callback failure must revoke device work
                self.reason = "capture_renew_failed"
                self.cancel.set()
                break

    def start(self):
        self.thread = threading.Thread(target=self._run, name="goods-lease", daemon=True)
        self.thread.start()
        return self

    def close(self):
        self.closed.set()
        if self.thread:
            self.thread.join(timeout=10)

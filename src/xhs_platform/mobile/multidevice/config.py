"""Explicit stable targets; legacy one-device files remain accepted."""

import hashlib
import socket
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from xhs_platform.mobile.device.session import DEFAULT_ADB

TaskType = Literal["collect_goods", "collect_notes", "collect_shop_goods", "collect_note_comments"]


class DeviceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    device_id: str = Field(min_length=1, max_length=128)
    serial: str = Field(min_length=1, max_length=256)
    capture_port: int = Field(ge=1024, le=65535, strict=True)
    task_types: list[TaskType] = Field(default_factory=lambda: ["collect_goods"], min_length=1)
    reconcile: bool = False

    @model_validator(mode="after")
    def unique_types(self):
        if len(set(self.task_types)) != len(self.task_types):
            raise ValueError("Repeated task types")
        return self

    @property
    def namespace(self):
        return hashlib.sha256(self.device_id.encode()).hexdigest()[:24]


class Configuration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    devices: list[DeviceConfig] = Field(min_length=1, max_length=2)
    api_url: str = "http://127.0.0.1:18000"
    adb_path: str = DEFAULT_ADB
    capture_python: Path = Path("data/capture-runtime/bin/python")
    confdir: Path = Path.home() / ".mitmproxy"
    outbox_path: Path = Path("data/collector-agent.db")
    evidence_root: Path = Path("data/evidence/mobile")
    status_path: Path = Path("data/runtime/mobile-status.json")
    state_directory: Path = Path.home() / ".xhs-selection-platform" / "capture"
    instance_key: str = "mobile-collector"
    host_id: str = Field(default_factory=socket.gethostname)
    allow_temporary_proxy: bool = False
    drain: bool = False
    once: bool = False
    poll_seconds: float = Field(default=3, ge=0.1, le=60)

    @model_validator(mode="before")
    @classmethod
    def legacy(cls, value):
        if isinstance(value, dict) and "devices" not in value:
            value = dict(value)
            device = {
                k: value.pop(k)
                for k in ("device_id", "serial", "capture_port", "task_types", "reconcile")
                if k in value
            }
            device.setdefault("capture_port", 18889)
            value["devices"] = [device]
        return value

    @model_validator(mode="after")
    def validate_targets(self):
        url = urlsplit(self.api_url)
        if (
            url.scheme != "http"
            or url.hostname not in ("localhost", "127.0.0.1")
            or url.username
            or url.password
        ):
            raise ValueError("Explicit local API required")
        for field in ("device_id", "serial", "capture_port", "namespace"):
            values = [getattr(d, field) for d in self.devices]
            if len(set(values)) != len(values):
                raise ValueError("Duplicate device target or capture port")
        if not self.instance_key.strip() or not self.host_id.strip():
            raise ValueError("Explicit Agent identity required")
        if not self.evidence_root.resolve().is_relative_to(
            (Path.cwd() / "data/evidence").resolve()
        ):
            raise ValueError("Evidence must be under this checkout data/evidence")
        return self

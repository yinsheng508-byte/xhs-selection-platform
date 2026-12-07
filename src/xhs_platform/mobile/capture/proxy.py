"""Device resource ownership, durable intent journal and exact proxy restoration."""

from xhs_platform.core import filelock as fcntl
import hashlib
import getpass
import json
import os
import re
import shlex
import subprocess
import time
import uuid
from pathlib import Path

from .models import CaptureError, canonical, text

KEYS = (
    "http_proxy",
    "global_http_proxy_host",
    "global_http_proxy_port",
    "global_http_proxy_exclusion_list",
    "global_proxy_pac_url",
)
DEFAULT_STATE = Path.home() / ".xhs-selection-platform" / "capture"


def private_directory(path):
    path = Path(path)
    if path.is_symlink():
        raise CaptureError("unsafe_directory")
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    if os.name == "nt":
        user = getpass.getuser()
        result = subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/remove:g", "*S-1-1-0",
             "*S-1-5-11", "*S-1-5-32-545", "/grant:r", f"{user}:(OI)(CI)F"],
            capture_output=True, text=True, check=False,
        )
        if result.returncode:
            raise CaptureError("unsafe_directory")
    elif path.stat().st_mode & 0o077:
        raise CaptureError("unsafe_directory")
    return path


def atomic_json(path, payload):
    path = Path(path)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(canonical(payload))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        if os.name != "nt":
            directory_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)


def read_private_json(path, limit=65536):
    path = Path(path)
    try:
        if (path.is_symlink() or (os.name != "nt" and path.stat().st_mode & 0o077)
                or path.stat().st_size > limit):
            raise CaptureError("invalid_journal")
        return json.loads(path.read_bytes())
    except (ValueError, OSError):
        raise CaptureError("invalid_journal") from None


def valid_journal(record, resource):
    def snapshot(value):
        return (
            isinstance(value, dict)
            and set(value) == set(KEYS)
            and all(v is None or isinstance(v, str) for v in value.values())
        )

    return (
        isinstance(record, dict)
        and type(record.get("version")) is int
        and record["version"] == 1
        and record.get("resource_id") == resource
        and text(record.get("instance_id"), 256) is not None
        and snapshot(record.get("original"))
        and "owned" in record
        and (record["owned"] is None or snapshot(record["owned"]))
        and type(record.get("port")) is int
        and 1024 <= record["port"] <= 65535
        and isinstance(record.get("phase"), str)
        and record.get("phase")
        in {"prepared", "reverse_preparing", "proxy_preparing", "active", "restoring", "released"}
        and type(record.get("direct_intent", False)) is bool
        and type(record.get("proxy_intent")) is bool
        and type(record.get("reverse_intent")) is bool
    )


class ResourceLock:
    def __init__(self, directory, resource):
        directory = private_directory(directory)
        self.path = directory / (hashlib.sha256(resource.encode()).hexdigest() + ".lock")
        self.fd = None

    def acquire(self):
        if self.fd is not None:
            raise CaptureError("resource_busy", "conflict")
        if self.path.is_symlink():
            raise CaptureError("invalid_lock")
        self.fd = os.open(self.path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            if os.name != "nt" and os.fstat(self.fd).st_mode & 0o077:
                raise CaptureError("invalid_lock")
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (OSError, CaptureError):
            self.close()
            raise CaptureError("resource_busy", "conflict") from None

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


class AdbBackend:
    def __init__(self, adb, serial):
        self.adb = str(Path(adb).resolve(strict=True))
        self.serial = serial
        self.serialno = self.call("shell", "getprop", "ro.serialno")
        self.boot_id = self.call("shell", "cat", "/proc/sys/kernel/random/boot_id")
        if text(self.boot_id, 256) is None:
            raise CaptureError("device_unproven", "conflict")
        # MuMu has no ro.serialno; aliases share the verified Android boot identity.
        self.resource_id = self.serialno or "boot:" + self.boot_id

    def call(self, *args):
        try:
            result = subprocess.run(
                [self.adb, "-s", self.serial, *args],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if result.returncode:
                raise CaptureError("adb_failed")
            return result.stdout.strip()
        except (subprocess.TimeoutExpired, OSError):
            raise CaptureError("adb_failed") from None

    def verify(self):
        if (
            self.call("shell", "getprop", "ro.serialno") != self.serialno
            or self.call("shell", "cat", "/proc/sys/kernel/random/boot_id") != self.boot_id
        ):
            raise CaptureError("device_binding_changed", "conflict")

    def read(self):
        self.verify()
        values = {}
        for line in self.call("shell", "settings", "list", "global").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                if key in KEYS:
                    values[key] = value
        return {key: values.get(key) for key in KEYS}

    def put(self, key, value):
        self.verify()
        if key not in KEYS:
            raise CaptureError("invalid_proxy_key", "validation")
        command = (
            "settings delete global " + key
            if value is None
            else "settings put global " + key + " " + shlex.quote(value)
        )
        self.call("shell", command)

    def wait_direct(self):
        # Android caches the proxy separately from Settings. Deleting HTTP_PROXY
        # does not clear that cache; wait for the normal :0 update to broadcast.
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            output = self.call(
                "shell",
                "dumpsys activity broadcasts | sed -n "
                "'/Sticky action android.intent.action.PROXY_CHANGE:/{n;n;p;}'",
            )
            proxies = re.findall(r"PROXY_INFO=\[([^]]*)\] (\d+) xl=", output)
            if (
                proxies
                and len(proxies) == len(output.splitlines())
                and all(host == "" and port == "0" for host, port in proxies)
            ):
                return
            time.sleep(0.1)
        raise CaptureError("proxy_restore_readback_failed")

    def reverse(self, port):
        self.verify()
        for line in self.call("reverse", "--list").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[-2] == f"tcp:{port}":
                return parts[-1]
        return None

    def add_reverse(self, port):
        self.verify()
        try:
            self.call("reverse", "--no-rebind", f"tcp:{port}", f"tcp:{port}")
        except CaptureError:
            if self.reverse(port) is not None:
                raise CaptureError("reverse_busy", "conflict") from None
            raise

    def remove_reverse(self, port):
        self.verify()
        self.call("reverse", "--remove", f"tcp:{port}")


class ProxyLease:
    def __init__(self, backend, port, *, directory=DEFAULT_STATE):
        if type(port) is not int or not 1024 <= port <= 65535:
            raise CaptureError("invalid_port", "validation")
        self.backend, self.port = backend, port
        self.directory = private_directory(directory)
        self.lock = ResourceLock(self.directory, backend.resource_id)
        self.path = self.lock.path.with_suffix(".json")
        self.record = None

    def acquire(self, invalidate=lambda: None):
        self.lock.acquire()
        try:
            if self.path.exists():
                record = read_private_json(self.path)
                if not valid_journal(record, self.backend.resource_id):
                    raise CaptureError("invalid_journal")
                self.record = record
                if record["phase"] != "released":
                    invalidate()
                    self.recover()
            return self
        except BaseException:
            self.lock.close()
            raise

    def prepare(self, instance):
        if self.lock.fd is None:
            raise CaptureError("ownership_required")
        original = self.backend.read()
        if set(original) != set(KEYS):
            raise CaptureError("invalid_proxy_snapshot")
        if any(
            original[k] not in (None, "", "0" if k == "global_http_proxy_port" else ":0" if k == "http_proxy" else "")
            for k in KEYS
        ):
            raise CaptureError("proxy_not_owned", "conflict")
        if self.backend.reverse(self.port) is not None:
            raise CaptureError("reverse_not_owned", "conflict")
        self.record = {
            "version": 1,
            "resource_id": self.backend.resource_id,
            "instance_id": instance,
            "port": self.port,
            "original": original,
            "owned": None,
            "phase": "prepared",
            "proxy_intent": False,
            "reverse_intent": False,
        }
        self.save()

    def save(self):
        atomic_json(self.path, self.record)

    def activate(self):
        r = self.record
        if self.backend.read() != r["original"] or self.backend.reverse(self.port) is not None:
            raise CaptureError("resource_changed", "conflict")
        r.update(reverse_intent=True, phase="reverse_preparing")
        self.save()
        try:
            self.backend.add_reverse(self.port)
        except CaptureError as e:
            if e.code == "CAPTURE_REVERSE_BUSY":
                r["reverse_intent"] = False
                self.save()
            raise
        if self.backend.reverse(self.port) != f"tcp:{self.port}":
            raise CaptureError("reverse_readback_failed")
        if self.backend.read() != r["original"]:
            raise CaptureError("proxy_restore_conflict", "conflict")
        r.update(proxy_intent=True, phase="proxy_preparing")
        self.save()
        self.backend.put("http_proxy", f"127.0.0.1:{self.port}")
        current = self.backend.read()
        if current not in self.possible_owned():
            raise CaptureError("proxy_restore_conflict", "conflict")
        r.update(owned=current, phase="active")
        self.save()

    def possible_owned(self):
        original, port = self.record["original"], self.record["port"]
        partial = {**original, "http_proxy": f"127.0.0.1:{port}"}
        full = {
            **partial,
            "global_http_proxy_host": "127.0.0.1",
            "global_http_proxy_port": str(port),
        }
        # A fresh Android SettingsProvider initializes these previously absent
        # empty fields when http_proxy is set for the first time. Only accept
        # these known empty defaults together with our exact loopback/port.
        initialized = {
            **full,
            "global_http_proxy_exclusion_list": original["global_http_proxy_exclusion_list"] or "",
            "global_proxy_pac_url": original["global_proxy_pac_url"] or "",
        }
        return partial, full, initialized

    def recover(self):
        r = self.record
        if not r or r["phase"] == "released":
            return True
        original, port = r["original"], r["port"]
        if r["proxy_intent"]:
            current = self.backend.read()
            owners = [r["owned"]] if r["owned"] else self.possible_owned()
            allowed = current == original or current in owners
            if r["phase"] == "restoring" and r.get("direct_intent"):
                # A crash may leave the :0 transition or a partially restored
                # original snapshot. Only these exact known values are ours.
                direct = dict.fromkeys(KEYS, "")
                direct.update(http_proxy=":0", global_http_proxy_port="0")
                allowed |= any(
                    all(current[k] in (original[k], owner[k], direct[k]) for k in KEYS)
                    for owner in owners
                )
            if r["phase"] == "restoring":
                allowed |= any(
                    all(current[k] in (original[k], owner[k]) for k in KEYS) for owner in owners
                )
            if not allowed:
                raise CaptureError("proxy_restore_conflict", "conflict")
            r.update(phase="restoring", direct_intent=True)
            self.save()
            self.backend.put("http_proxy", ":0")
            self.backend.wait_direct()
            for key in KEYS:
                self.backend.put(key, original[key])
            if self.backend.read() != original:
                raise CaptureError("proxy_restore_readback_failed")
        if r["reverse_intent"]:
            mapping = self.backend.reverse(port)
            if mapping is not None:
                if mapping != f"tcp:{port}":
                    raise CaptureError("reverse_restore_conflict", "conflict")
                self.backend.remove_reverse(port)
            if self.backend.reverse(port) is not None:
                raise CaptureError("reverse_restore_readback_failed")
        # Check even when activation never happened, without rewriting external settings.
        if self.backend.read() != original:
            raise CaptureError("proxy_restore_conflict", "conflict")
        r["phase"] = "released"
        self.save()
        return True

    def close(self):
        self.lock.close()

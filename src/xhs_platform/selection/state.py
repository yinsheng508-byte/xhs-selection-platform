"""Private request receipts and references, never a business store."""

from xhs_platform.core import filelock as fcntl
import hashlib
import json
import os
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from xhs_platform.contracts.core import CoreError


class State:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()

    def path(self, kind, key):
        return self.root / kind / (hashlib.sha256(key.encode()).hexdigest() + ".json")

    def read(self, kind, key):
        path = self.path(kind, key)
        return json.loads(path.read_text()) if path.exists() else {}

    def write(self, kind, key, value):
        path = self.path(kind, key)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = path.with_suffix("." + uuid4().hex + ".tmp")
        try:
            with temporary.open("x", encoding="utf-8") as file:
                os.chmod(temporary, 0o600)
                json.dump(value, file, ensure_ascii=False, default=str)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    @contextmanager
    def lock(self, kind, key):
        path = self.path(kind, key).with_suffix(".lock")
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with path.open("a") as file:
            os.chmod(path, 0o600)
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise CoreError("REQUEST_BUSY", "conflict") from None
            try:
                yield
            finally:
                fcntl.flock(file, fcntl.LOCK_UN)

    def bind(self, key, **values):
        if key:
            with self.lock("contexts", key):
                self.write("contexts", key, self.read("contexts", key) | values)

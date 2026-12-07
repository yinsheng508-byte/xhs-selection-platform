"""Private run journal; deliberately never imports the central DB configuration."""

from xhs_platform.core import filelock as fcntl
import hashlib
import json
import os
import re
import sqlite3
import uuid
from pathlib import Path

from .models import RankingError, new_run, now
from .redaction import clean


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    raw = json.dumps(clean(value), ensure_ascii=False, indent=2).encode()
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    if os.name != "nt":
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    return hashlib.sha256(raw).hexdigest()


class RunLock:
    def __init__(self, root):
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.fd = (root / ".writer.lock").open("a+")
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.fd.close()
            raise RankingError("RUN_BUSY") from None

    def close(self):
        self.fd.close()


class Store:
    def __init__(self, root, run_id):
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", run_id):
            raise RankingError("INVALID_RUN_ID")
        self.directory = Path(root).resolve() / run_id
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.directory / "state.sqlite"
        self.db = sqlite3.connect(self.path, timeout=3)
        os.chmod(self.path, 0o600)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS run (id INTEGER PRIMARY KEY, body TEXT)")
        self.db.commit()

    def load(self):
        row = self.db.execute("SELECT body FROM run WHERE id=1").fetchone()
        if row is None:
            raise RankingError("RUN_NOT_FOUND")
        return json.loads(row[0])

    def save(self, run):
        run["updated_at"] = now()
        with self.db:
            self.db.execute(
                "INSERT INTO run VALUES(1,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                (json.dumps(clean(run), ensure_ascii=False),),
            )

    def evidence(self, value):
        raw = json.dumps(clean(value), ensure_ascii=False, sort_keys=True).encode()
        digest = hashlib.sha256(raw).hexdigest()
        relative = "evidence/" + digest + ".json"
        if not (self.directory / relative).exists():
            atomic_json(self.directory / relative, clean(value))
        return relative

    def close(self):
        self.db.close()

    @classmethod
    def create(cls, root):
        run_id = uuid.uuid4().hex
        store = cls(root, run_id)
        store.save(new_run(run_id))
        return store

    @classmethod
    def active(cls, root):
        for path in sorted(Path(root).glob("*/state.sqlite"), reverse=True):
            with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
                row = db.execute("SELECT body FROM run WHERE id=1").fetchone()
                if row:
                    run = json.loads(row[0])
                    if run["run_state"] in {"created", "running", "needs_agent", "needs_human"}:
                        return run
        return None

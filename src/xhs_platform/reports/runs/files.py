import json
import os
from pathlib import Path
from uuid import uuid4

from xhs_platform.contracts.core import CoreError
from xhs_platform.reports.datasets.package import json_bytes, sha


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name('.' + path.name + '-' + uuid4().hex)
    try:
        temporary.write_bytes(json_bytes(value))
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def read_json(path):
    return json.loads(Path(path).read_bytes())


def safe_path(root, relative):
    root = Path(root).resolve()
    path = root / relative
    if Path(relative).is_absolute() or not path.resolve().is_relative_to(root):
        raise CoreError("REPORT_PATH_INVALID", "validation")
    if any(p.is_symlink() for p in [path, *path.parents] if p != root.parent):
        raise CoreError("REPORT_PATH_INVALID", "validation")
    return path


def inventory(root):
    result = []
    for p in sorted(Path(root).rglob('*')):
        if p.is_symlink():
            raise CoreError("REPORT_PATH_INVALID", "validation")
        if p.is_file() and p.name != 'manifest.json':
            content = p.read_bytes()
            result.append({"path": p.relative_to(root).as_posix(), "bytes": len(content),
                           "sha256": sha(content)})
        elif p.is_file() and p.parent != root:
            content = p.read_bytes()
            result.append({"path": p.relative_to(root).as_posix(), "bytes": len(content),
                           "sha256": sha(content)})
    return result


def verify_inventory(root, rows):
    if inventory(root) != rows:
        raise CoreError("REPORT_INPUT_CHANGED", "validation")

"""Validated local observations, no default screen geometry."""
import base64
import hashlib
import io
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from .protocol import MobileError

MAX_XML = 2 * 1024 * 1024


def parse_ui(xml):
    if not isinstance(xml, str) or not xml.strip() or len(xml) > MAX_XML:
        raise MobileError("UI_DUMP_INVALID", "UI dump is empty or too large", "observation")
    if "<!DOCTYPE" in xml.upper() or "<!ENTITY" in xml.upper():
        raise MobileError("UI_DUMP_INVALID", "UI dump contains unsupported declarations", "observation")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise MobileError("UI_DUMP_INVALID", "UI dump is malformed", "observation") from exc
    if root.tag != "hierarchy" or not list(root.iter('node')):
        raise MobileError("UI_DUMP_INVALID", "UI dump has no nodes", "observation")
    return root


def make_observation(raw, binding_id, evidence_root, deadline):
    deadline.remaining()
    size = raw.get('size', [])
    if (len(size) != 2 or any(type(n) is not int or n <= 0 or n > 10000 for n in size)):
        raise MobileError("SCREEN_UNAVAILABLE", "Actual screen size unavailable", "observation")
    evidence = None
    if raw.get('image'):
        try:
            blob = base64.b64decode(raw['image'], validate=True)
            if len(blob) > 20 * 1024 * 1024:
                raise ValueError()
            with Image.open(io.BytesIO(blob)) as im:
                if list(im.size) != size or im.format not in ('JPEG', 'PNG'):
                    raise ValueError()
                im.load()
                fmt = im.format.lower()
            deadline.remaining()
        except (ValueError, OSError, UnidentifiedImageError) as exc:
            raise MobileError("SCREEN_UNAVAILABLE", "Invalid or mismatched screenshot", "observation") from exc
        path = Path(evidence_root) / f'{uuid.uuid4().hex}.{fmt}'
        try:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with path.open('xb') as f:
                f.write(blob)
            path.chmod(0o600)
        except OSError as exc:
            raise MobileError("EVIDENCE_WRITE_FAILED", "Cannot save screenshot", "storage") from exc
        evidence = {"path": str(path.resolve()), "mime": f'image/{fmt}', "size_bytes": len(blob),
                    "sha256": hashlib.sha256(blob).hexdigest(), "width": size[0], "height": size[1]}
    ui_error = None
    try:
        parse_ui(raw.get('xml'))
    except MobileError as exc:
        ui_error = exc.code
    obs = {**raw, "observation_id": uuid.uuid4().hex, "binding_id": binding_id,
           "captured_monotonic": time.monotonic(), "evidence": evidence,
           "ui_error": ui_error, "consistent": raw['before'] == raw['after'],
           "fingerprint": hashlib.sha256(json_identity(raw).encode()).hexdigest()}
    obs.pop('image', None)
    deadline.remaining()
    return obs


def json_identity(raw):
    import json
    return json.dumps([raw['before'], raw['after'], raw['size'], raw.get('rotation'), raw.get('xml')],
                      sort_keys=True)

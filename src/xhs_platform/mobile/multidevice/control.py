"""Target-only durable hold; ACK means the slot has released its owned resources."""

import hashlib
from pathlib import Path

from xhs_platform.mobile.capture.models import CaptureError
from xhs_platform.mobile.capture.proxy import atomic_json, read_private_json


def control_path(status_path):
    key = hashlib.sha256(str(Path(status_path).resolve()).encode()).hexdigest()[:20]
    return Path.home()/'.cache/xhs-platform/slots'/(key+'.sock')


def hold_path(config, device):
    return config.state_directory/'slot-holds'/(device.namespace+'.json')


def held(config, device):
    path = hold_path(config, device)
    if not path.exists():
        return False
    record = read_private_json(path)
    if record.get('device_id') != device.device_id or record.get('serial') != device.serial:
        raise CaptureError('slot_hold_identity_mismatch','conflict')
    return True


def write_hold(config, device):
    path = hold_path(config, device)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    atomic_json(path, {'device_id':device.device_id,'serial':device.serial,'automatic_resume':False})

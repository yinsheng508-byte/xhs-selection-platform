"""SDK primitives executed only by the owned child process."""
import base64
import re
import subprocess
import time
from datetime import UTC, datetime

from .protocol import MobileError


def primary_display(output):
    displays = list(re.finditer(r"^[ \t]*Display: mDisplayId=(\d+)\b[^\n]*$", output, re.MULTILINE))
    primary = [i for i, match in enumerate(displays) if match[1] == '0']
    if not primary:
        raise MobileError('OBSERVATION_INCONSISTENT', 'A unique primary display is required', 'observation')
    blocks = [output[displays[i].end():displays[i+1].start() if i+1 < len(displays) else len(output)]
              for i in primary]
    if len(blocks) == 1:
        return blocks[0]
    # Some LDPlayer window dumps repeat the same display section. Accept the
    # copy carrying current focus only when every copy agrees on geometry and
    # all reported foreground activities agree. Any disagreement is ambiguous.
    frames = [re.findall(r"^\s*DisplayFrames w=(\d+) h=(\d+) r=(\d+)\s*$", block,
                         re.MULTILINE) for block in blocks]
    sizes = [re.findall(r'\bcur=(\d+)x(\d+)\b', block) for block in blocks]
    focus = re.findall(r"^\s*mCurrentFocus=Window\{[^\n{}]*?\s+"
                       r"([A-Za-z0-9_.$]+)/([A-Za-z0-9_.$]+)\}\s*$", output, re.MULTILINE)
    if (any(len(value) != 1 for value in frames + sizes)
            or len(set(tuple(value[0]) for value in frames)) != 1
            or len(set(tuple(value[0]) for value in sizes)) != 1
            or len(focus) != len(primary) or len(set(focus)) != 1):
        raise MobileError('OBSERVATION_INCONSISTENT', 'Repeated display sections disagree', 'observation')
    focused = [block for block in blocks if 'mCurrentFocus=' in block]
    if len(focused) != 1:
        raise MobileError('OBSERVATION_INCONSISTENT', 'Current focus is ambiguous', 'observation')
    return focused[0]


def focused_current(output):
    # Current focus is authoritative; resumed/background Activity is not a substitute.
    block = primary_display(output)
    focus_lines = re.findall(r"^\s*mCurrentFocus=[^\n]*$", block, re.MULTILINE)
    focus = re.findall(r"^\s*mCurrentFocus=Window\{[^\n{}]*?\s+([A-Za-z0-9_.$]+)/([A-Za-z0-9_.$]+)\}\s*$", block, re.MULTILINE)
    if len(focus_lines) != 1 or len(focus) != 1:
        raise MobileError('OBSERVATION_INCONSISTENT', 'A unique current focus is required', 'observation')
    package, activity = focus[0]
    return {'package': package, 'activity': activity}


def display_state(output):
    state = display_geometry(output)
    return {'current': focused_current(output), **state}


def display_geometry(output):
    block = primary_display(output)
    frames = re.findall(r"^\s*DisplayFrames w=(\d+) h=(\d+) r=(\d+)\s*$", block, re.MULTILINE)
    if len(frames) != 1:
        raise MobileError('SCREEN_UNAVAILABLE', 'A unique current display frame is required', 'observation')
    width, height, rotation = map(int, frames[0])
    current_sizes = re.findall(r'\bcur=(\d+)x(\d+)\b', block)
    if current_sizes and (len(current_sizes) != 1 or tuple(map(int, current_sizes[0])) != (width, height)):
        raise MobileError('SCREEN_UNAVAILABLE', 'Current display dimensions disagree', 'observation')
    if not (0 < width <= 10000 and 0 < height <= 10000 and 0 <= rotation <= 3):
        raise MobileError('SCREEN_UNAVAILABLE', 'Invalid current display frame', 'observation')
    return {'size': [width, height], 'rotation': rotation}


def window_focus(output):
    focus_lines = re.findall(r"^\s*mCurrentFocus=[^\n]*$", output, re.MULTILINE)
    focus = re.findall(r"^\s*mCurrentFocus=Window\{[^\n{}]*?\s+"
                       r"([A-Za-z0-9_.$]+)/([A-Za-z0-9_.$]+)\}\s*$", output, re.MULTILINE)
    if len(focus_lines) != 1 or len(focus) != 1:
        raise MobileError('OBSERVATION_INCONSISTENT', 'A unique current focus is required', 'observation')
    return {'package': focus[0][0], 'activity': focus[0][1]}


def execute(device, adb_path, serial, op, params, emit, *, audit=None):
    trace = audit or (lambda *args, **kwargs: None)
    def shell(*args, allow_failure=False):
        left = device.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError()
        family = args[0] if args and args[0] in {"input", "am", "dumpsys", "cat", "pm", "pidof", "cmd"} else "other"
        try:
            r = subprocess.run([adb_path, "-s", serial, "shell", *args], capture_output=True,
                               check=False, timeout=left, text=True, encoding="utf-8",
                               errors="replace")
        except subprocess.TimeoutExpired:
            raise MobileError("ACTION_TIMEOUT", "Native command deadline exceeded", "timeout",
                              details={"command_family": family, "failure_kind": "timeout"}) from None
        if r.returncode and not allow_failure:
            diagnostic = (getattr(r, "stderr", "") + " " + (r.stdout or "")).lower()
            denied = any(x in diagnostic for x in ("permission denial", "permission denied", "inject_events", "securityexception"))
            raise MobileError("TRANSPORT_FAILED", "Target ADB command failed", "device",
                              details={"command_family": family, "return_code": r.returncode,
                                       "failure_kind": "permission_denied" if denied else "nonzero_exit"})
        return r.stdout.strip()

    def screen():
        # LDPlayer may append a stale window dump to the unqualified command.
        # Read the two focused subcommands, bracketing geometry with the same
        # current focus so a foreground transition cannot be misattributed.
        before = window_focus(shell('dumpsys', 'window', 'windows'))
        geometry = display_geometry(shell('dumpsys', 'window', 'displays'))
        after = window_focus(shell('dumpsys', 'window', 'windows'))
        if before != after:
            raise MobileError('OBSERVATION_INCONSISTENT', 'Foreground changed during geometry read',
                              'observation')
        return {'current': after, **geometry}

    def current():
        return screen()['current']

    boot = shell("cat", "/proc/sys/kernel/random/boot_id")
    if boot != params["identity"]:
        raise MobileError("DEVICE_IDENTITY_MISMATCH", "Android boot changed", "device")
    if op == "app.stop":
        emit({"event": "dispatch"})
        shell("am", "force-stop", "com.xingin.xhs")
        if shell("pidof", "com.xingin.xhs", allow_failure=True):
            raise MobileError("APP_STOP_FAILED", "App process remains", "action")
        return {"dispatched": True, "stopped": True}
    if op == "app.launch":
        package = "com.xingin.xhs"
        if not shell("pm", "path", package, allow_failure=True).startswith("package:"):
            raise MobileError("APP_NOT_INSTALLED", "Target App is not installed", "action")
        resolved = shell("cmd", "package", "resolve-activity", "--brief", "-c",
                         "android.intent.category.LAUNCHER", package).splitlines()
        component = resolved[-1] if resolved else ""
        if not re.fullmatch(re.escape(package) + r"/[A-Za-z0-9_.$]+", component):
            raise MobileError("APP_FOREGROUND_FAILED", "Launcher is unavailable", "action")
        emit({"event": "dispatch"})
        shell("am", "start", "-a", "android.intent.action.MAIN", "-c",
              "android.intent.category.LAUNCHER", "-n", component)
        return {"dispatched": True}
    if op == "app.route_identity":
        from xhs_platform.mobile.goods.seller_completion import resumed_identity
        before = current()
        if before != params["expected"]:
            raise MobileError("TARGET_STALE", "Foreground changed", "validation")
        value = resumed_identity(shell("dumpsys", "activity", "activities"))
        if current() != before:
            raise MobileError("TARGET_STALE", "Foreground changed", "validation")
        return value
    if op == "clipboard.read":
        value = device.clipboard or ""
        if not isinstance(value, str) or len(value) > 32768:
            raise MobileError("CLIPBOARD_UNAVAILABLE", "Clipboard exceeds read budget", "observation")
        return {"text": value}
    if op == "observe":
        trace('observe.current')
        first = screen()
        before, size, rotation = first['current'], first['size'], first['rotation']
        trace('observe.hierarchy')
        xml = device.dump_hierarchy(compressed=False)
        image = None
        if params.get('screenshot'):
            shot = subprocess.run([adb_path, '-s', serial, 'exec-out', 'screencap', '-p'],
                                  capture_output=True, check=False,
                                  timeout=max(.001, device.deadline - time.monotonic()))
            if shot.returncode or not shot.stdout:
                raise MobileError('SCREEN_UNAVAILABLE', 'ADB screenshot failed', 'observation')
            image = base64.b64encode(shot.stdout).decode('ascii')
        trace('observe.after')
        last = screen()
        after = last['current']
        if last['size'] != size or last['rotation'] != rotation:
            after = {**after, 'geometry_changed': True}
        return {'before': before, 'after': after, 'size': size, 'rotation': rotation,
                'xml': xml, 'image': image, 'captured_at': datetime.now(UTC).isoformat()}
    if op in {'app.tap', 'app.input', 'app.swipe', 'app.back', 'popup.dismiss', 'app.shop', 'app.goods', 'app.note'}:
        from ..actions.targets import resolve
        from ..page_detection import detect, popup_target
        trace('validate.current')
        state = screen()
        before, size = state['current'], state['size']
        trace('validate.hierarchy')
        xml = device.dump_hierarchy(compressed=False)
        page = detect({'after': before, 'xml': xml})
        expected = params['expected']
        if (before != expected['current'] or size != expected['size']
                or page['page_type'] != expected['page_type']
                or page['page_type'] in ('unknown', 'risk_challenge')):
            raise MobileError('TARGET_STALE', 'Page changed before dispatch', 'validation')
        popup = popup_target(xml)
        if op == 'popup.dismiss' and popup != params.get('selector'):
            raise MobileError('TARGET_STALE', 'Popup changed before dispatch', 'validation')
        if op != 'popup.dismiss' and popup:
            raise MobileError('TARGET_OCCLUDED', 'Popup covers current page', 'validation')
        if params.get('selector'):
            target = resolve(xml, size, params['selector'], editable=op == 'app.input')
            if target['bounds'] != params['bounds']:
                raise MobileError('TARGET_STALE', 'Target moved before dispatch', 'validation')
        if params.get('goods_card'):
            from xhs_platform.contracts.core import CoreError

            from ..goods.detail import card_anchor
            card = params['goods_card']
            try:
                anchor = card_anchor({'xml': xml, 'size': size, 'observation_id': 'dispatch'},
                                     card['row'], card['rows'])
            except (CoreError, KeyError, ValueError):
                anchor = None
            if anchor is None:
                raise MobileError('TARGET_STALE', 'Product card changed before dispatch', 'validation')
        trace('validate.done')
        if op == 'app.swipe' and device.deadline - time.monotonic() <= params['duration']:
            raise MobileError('ACTION_TIMEOUT', 'Insufficient time for the requested gesture', 'action')
        emit({'event': 'dispatch'})
        if op == 'app.shop':
            from urllib.parse import urlencode
            shell('am', 'start', '-a', 'android.intent.action.VIEW', '-p', 'com.xingin.xhs',
                  '-d', 'xhsdiscover://shop_detail?' + urlencode({'seller_id': params['seller_id']}))
        elif op == 'app.note':
            from urllib.parse import quote
            shell('am', 'start', '-a', 'android.intent.action.VIEW', '-p', 'com.xingin.xhs',
                  '-d', 'xhsdiscover://item/' + quote(params['note_id'], safe=''))
        elif op == 'app.goods':
            from urllib.parse import quote
            shell('am', 'start', '-a', 'android.intent.action.VIEW', '-p', 'com.xingin.xhs',
                  '-d', 'xhsdiscover://goods_detail/' + quote(params['goods_id'], safe=''))
        elif op in ('app.tap', 'popup.dismiss'):
            device.click(*params['point'])
        elif op == 'app.input':
            # Direct setText, no must_wait or implicit click/IME/clipboard changes.
            obj = device(**params['selector'])
            if params['text']:
                device.jsonrpc.setText(obj.selector, params['text'])
            else:
                device.jsonrpc.clearTextField(obj.selector)
        elif op == 'app.swipe':
            trace('swipe.enter')
            # One native gesture, never an SDK-timeout fallback or replay.
            # shell() consumes the same absolute RPC deadline after validation.
            trace('adb.swipe.enter', left=device.deadline-time.monotonic())
            duration_ms = str(round(params['duration'] * 1000))
            shell('input', 'touchscreen', 'swipe',
                  *(str(value) for value in (*params['start'], *params['end'])), duration_ms)
            trace('adb.swipe.return')
            trace('swipe.return')
        else:
            trace('adb.back.enter', left=device.deadline-time.monotonic())
            shell('input', 'keyevent', 'KEYCODE_BACK')
            trace('adb.back.return')
        return {'ack': True}
    if op in {'app.open', 'app.foreground', 'app.background'}:
        from ..page_detection import PACKAGE, detect
        current = current()
        if op == 'app.background':
            if current.get('package') != PACKAGE:
                return {'dispatched': False}
            emit({'event': 'dispatch'})
            device.press('home')
            return {'dispatched': True}
        if not shell('pm', 'path', PACKAGE, allow_failure=True).startswith('package:'):
            raise MobileError('APP_NOT_INSTALLED', 'Xiaohongshu is not installed', 'action')
        if op == 'app.foreground' and not shell('pidof', PACKAGE, allow_failure=True):
            raise MobileError('APP_NOT_RUNNING', 'Use explicit app.open to start the App', 'action')
        page = detect({'after': current, 'xml': device.dump_hierarchy(compressed=False)})
        if page['page_type'] == 'risk_challenge':
            raise MobileError('RISK_CHALLENGE', 'Page requires manual handling', 'risk')
        if current.get('package') == PACKAGE:
            return {'dispatched': False}
        components = shell('cmd', 'package', 'resolve-activity', '--brief', '-c',
                           'android.intent.category.LAUNCHER', PACKAGE).splitlines()
        component = components[-1] if components else ''
        if not re.fullmatch(re.escape(PACKAGE) + r'/[A-Za-z0-9_.$]+', component):
            raise MobileError('APP_FOREGROUND_FAILED', 'Launcher activity unavailable', 'action')
        emit({'event': 'dispatch'})
        shell('am', 'start', '-a', 'android.intent.action.MAIN', '-c',
              'android.intent.category.LAUNCHER', '-n', component)
        return {'dispatched': True}
    if op == "probe":
        return device.info
    raise MobileError("INVALID_PAYLOAD", "Unsupported device primitive", "validation")

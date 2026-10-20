"""Target-only direct recovery using original device/capture ownership locks."""

import hashlib
import json
import plistlib
import re
import time
from dataclasses import asdict
from pathlib import Path

from xhs_platform.contracts.core import CoreError
from xhs_platform.core.runtime import Runtime, RuntimeFailure
from xhs_platform.mobile.capture.models import CaptureError
from xhs_platform.mobile.capture.proxy import (
    DEFAULT_STATE,
    KEYS,
    AdbBackend,
    ProxyLease,
    read_private_json,
)
from xhs_platform.mobile.device.protocol import MobileError
from xhs_platform.mobile.device.session import DEFAULT_ADB, DeviceSession
from xhs_platform.selection.service import ROOT


def hold_online_slot(device_id, serial):
    from xhs_platform.mobile.capture.ipc import call
    root = Path.home()/".cache/xhs-platform/slots"
    for path in root.glob("*.sock"):
        try:
            call(path,"status",{"device_id":device_id,"serial":serial},timeout=1)
        except CaptureError:
            continue  # Another target or a stale endpoint; never send it a stop.
        deadline = time.monotonic()+35
        try:
            status = call(path,"hold",{"device_id":device_id,"serial":serial},timeout=2)
            while status.get("hold_ack") is not True:
                if time.monotonic() >= deadline:
                    raise CoreError("D01_SLOT_HOLD_TIMEOUT", "conflict")
                time.sleep(.2)
                status = call(path,"status",{"device_id":device_id,"serial":serial},timeout=2)
        except CaptureError:
            raise CoreError("D01_SLOT_CONTROL_NOT_READY", "conflict") from None
        return ["slot:"+device_id]
    return []


def stop_claiming(device_id, serial):
    """Only stop an owned single-device job; never stop a shared/D01 Agent."""
    runtime = None
    stopped = hold_online_slot(device_id,serial)
    for path in (Path.home() / "Library/LaunchAgents").glob(
        "local.xhs-selection.*.collector.plist"
    ):
        with path.open("rb") as file:
            spec = plistlib.load(file)
        env = spec.get("EnvironmentVariables", {})
        config_path = env.get("XHS_COLLECTOR_CONFIG_PATH")
        if not config_path:
            continue
        config = json.loads(Path(config_path).read_text())
        slots = config.get("devices") or config.get("slots")
        if slots:
            values = slots.values() if isinstance(slots, dict) else slots
            if any(
                slot.get("device_id") == device_id or slot.get("serial") == serial
                for slot in values
            ):
                if "slot:"+device_id in stopped:
                    continue
                from xhs_platform.mobile.capture.ipc import call
                from xhs_platform.mobile.multidevice.control import control_path
                path = control_path(config.get("status_path", "data/runtime/mobile-status.json"))
                deadline = time.monotonic() + 35
                try:
                    state = call(path, "hold", {"device_id":device_id,"serial":serial}, timeout=2)
                    while state.get("hold_ack") is not True:
                        if time.monotonic() >= deadline:
                            raise CoreError("D01_SLOT_HOLD_TIMEOUT", "conflict")
                        time.sleep(.2)
                        state = call(path,"status",{"device_id":device_id,"serial":serial},timeout=2)
                except CaptureError:
                    raise CoreError("D01_SLOT_CONTROL_NOT_READY", "conflict") from None
                stopped.append("slot:"+device_id)
            continue
        if config.get("serial") != serial and config.get("device_id") != device_id:
            continue
        if config.get("serial") != serial or config.get("device_id") != device_id:
            raise CoreError("DEVICE_BINDING_MISMATCH", "validation")
        if env.get("XHS_REPOSITORY_ROOT") != str(ROOT):
            raise CoreError("EXTERNAL_DEVICE_OWNER", "conflict")
        runtime = runtime or Runtime(ROOT, require_settings=False)
        job = runtime.job("collector")
        if job["loaded"]:
            runtime.stop_one("collector")
            stopped.append(runtime.label("collector"))
    return stopped


def set_direct(backend):
    for key in KEYS:
        backend.put(key, None)
    # Clearing Settings alone leaves Android's cached proxy. :0 triggers its normal broadcast.
    backend.put("http_proxy", ":0")
    deadline = time.monotonic() + 4
    while True:
        output = backend.call("shell", "dumpsys activity broadcasts")
        section = output.split("Sticky action android.intent.action.PROXY_CHANGE:", 1)
        lines = section[-1].splitlines()[:5] if len(section) == 2 else []
        matches = re.findall(r"PROXY_INFO=\[([^]]*)\] (\d+) xl=", "\n".join(lines))
        if matches and all(host == "" and port == "0" for host, port in matches):
            break
        if time.monotonic() >= deadline:
            raise CoreError("DIRECT_PROXY_CACHE_UNVERIFIED", "technical")
        time.sleep(0.1)
    # Keep Android's cleared cache, then restore the original collector-compatible
    # empty Setting. Leaving ':0' behind makes the existing prepare reject it.
    backend.put("http_proxy", None)
    after = backend.read()
    if after["http_proxy"] not in (None, "") or any(
        after[k] not in (None, "", "0") for k in KEYS if k != "http_proxy"
    ):
        raise CoreError("DIRECT_PROXY_READBACK_FAILED", "technical")
    return after


def received_bytes(backend):
    """Read this App's non-loopback traffic; unsupported kernels return unknown."""
    try:
        info = backend.call("shell", "cmd", "package", "list", "packages", "-U", "com.xingin.xhs")
        match = re.search(r"package:com\.xingin\.xhs uid:(\d+)", info)
        if not match:
            return None
        uid = match[1]
        lines = backend.call("shell", "cat", "/proc/net/xt_qtaguid/stats").splitlines()
        keys = lines[0].split()
        rows = [dict(zip(keys, line.split())) for line in lines[1:]]
        matched = [row for row in rows if row.get("uid_tag_int") == uid
                   and row.get("acct_tag_hex") == "0x0" and row.get("iface") != "lo"]
        return sum(int(row["rx_bytes"]) for row in matched) if matched else None
    except (CaptureError, ValueError, KeyError, IndexError):
        return None


def device_received_bytes(backend):
    try:
        value = backend.call("shell", "cat", "/sys/class/net/wlan0/statistics/rx_bytes").strip()
        return int(value) if value.isdecimal() else None
    except (CaptureError, ValueError):
        return None


def content_labels(observation):
    from xhs_platform.mobile.device.observation import parse_ui
    values = set()
    for node in parse_ui(observation["xml"]).iter("node"):
        for key in ("text", "content-desc"):
            value = node.get(key, "").strip()
            if len(value) >= 5:
                values.add(value)
    return values


def verify_app_network(backend, session, before, *, device_before=None, previous_content=None):
    from xhs_platform.mobile.device.protocol import Deadline
    from xhs_platform.mobile.page_detection import detect

    deadline = time.monotonic() + 8
    while True:
        observation = session.observe(Deadline(10), screenshot=True)
        after = received_bytes(backend) if before is not None else None
        page = detect(observation)
        content = False
        if page["page_type"] not in ("unknown", "risk_challenge") and not observation.get(
            "ui_error"
        ):
            labels = content_labels(observation)
            failed = any(
                any(word in label for word in ("网络异常", "刷新重试", "网络好像断了"))
                for label in labels
            )
            failed = failed or any(word in observation["xml"] for word in ("网络异常", "刷新重试", "网络好像断了"))
            content = not failed and sum(len(label) >= 5 for label in labels) >= 3
        device_after = device_received_bytes(backend) if device_before is not None else None
        changed = bool(previous_content is not None and content and labels != previous_content)
        fresh_device_content = (device_before is not None and device_after is not None
                                and device_after > device_before and changed)
        verified = (
            ((before is not None and after is not None and after > before)
             or fresh_device_content)
            and content
            and observation["consistent"]
        )
        if verified or (before is None and device_before is None) or time.monotonic() >= deadline:
            return observation, {
                "verified": verified,
                "basis": "app_uid_rx" if before is not None else
                         "device_rx_and_changed_app_refresh" if verified else "insufficient",
                "uid_counter_supported":before is not None,
                "device_rx_before":device_before,
                "device_rx_after":device_after,
                "fresh_content_changed":changed,
                "rx_before": before,
                "rx_after": after,
                "content_visible": content,
                "page_type": page["page_type"],
            }
        time.sleep(0.5)


def _recover(service, request, step):
    p = request.params
    device_id, serial = p.get("device_id"), p.get("serial")
    if not device_id or not serial:
        raise CoreError(
            "DEVICE_TARGET_REQUIRED",
            "validation",
            message="提供明确device_id及其已核对ADB serial；不可自动挑第一台。",
        )
    adb_path = p.get("adb_path", DEFAULT_ADB)
    backend = AdbBackend(adb_path, serial)
    stopped = stop_claiming(device_id, serial)
    session = DeviceSession(
        device_id, serial, adb_path=adb_path, evidence_root=service.state.root / "network-evidence"
    )
    lease = None
    result = {
        "device_id": device_id,
        "serial": serial,
        "stopped_collectors": stopped,
        "claiming": "stopped",
        "automatic_resume": False,
    }
    try:
        # A live/unmanaged owner or SDK retains this exact physical-boot lock.
        result["phase"] = "device_connect"
        session.connect(timeout=20, reconcile=True)
        state_dir = DEFAULT_STATE
        journal_path = state_dir / (
            hashlib.sha256(backend.resource_id.encode()).hexdigest() + ".json"
        )
        journal = read_private_json(journal_path) if journal_path.exists() else None
        lease = ProxyLease(backend, journal["port"] if journal else 18180, directory=state_dir)
        lease.acquire()  # Original recovery only removes its own exact reverse/sidecar state.
        result["phase"] = "set_direct"
        result["before"] = backend.read()
        result["after"] = set_direct(backend)
        result["owned_reverse_removed"] = backend.reverse(lease.port) is None if journal else None
        result["proxy_cache_direct"] = True
        # One target-only cold App refresh; don't infer live network from a blank proxy field.
        rx_before = received_bytes(backend)
        from xhs_platform.mobile.actions import MobileTools

        tools = MobileTools(session, {"test_run_id": request.request_id})
        result["phase"] = "app_stop"
        stopped_app = tools.call("app.stop", timeout=10)
        if not stopped_app.ok:
            raise CoreError("APP_STOP_FAILED", "technical", message=stopped_app.error["code"])
        result["phase"] = "app_launch"
        opened = tools.call("app.launch", timeout=25)
        if not opened.ok:
            raise CoreError("APP_REOPEN_FAILED", "technical", message=opened.error["code"])
        device_before = previous_content = None
        if rx_before is None:
            from xhs_platform.mobile.device.protocol import Deadline
            device_before = device_received_bytes(backend)
            if device_before is not None:
                result["phase"] = "fresh_app_refresh"
                before_refresh = session.observe(Deadline(10))
                previous_content = content_labels(before_refresh)
                width, height = before_refresh["size"]
                refreshed = tools.call("app.swipe", timeout=10,
                    start=[width//2,int(height*.3)], end=[width//2,int(height*.8)],duration=.5)
                if not refreshed.ok:
                    raise CoreError("APP_REFRESH_FAILED", "technical", message=refreshed.error["code"])
        result["phase"] = "verify_network"
        observation, network = verify_app_network(backend, session, rx_before,
            device_before=device_before, previous_content=previous_content)
        result.update(
            execution_state="direct_verified" if network["verified"] else "direct_configured",
            app_open=asdict(opened),
            app_evidence=observation.get("evidence"),
            app_consistent=observation["consistent"],
            network_verified=network["verified"],
            network_evidence=network,
            note="代理及缓存直连，目标App刷新与流量证据已核对，具体口径见network_evidence；保持停采。"
            if network["verified"]
            else "代理及Android缓存已直连，目标保持停采。App启动不等于联网；网络验证未取得充分证据。",
        )
        result["phase"] = "finished"
        service.state.write("network", request.request_id, result)
        return result
    except CoreError as exc:
        exc.error.target = {
            "device_id": device_id,
            "serial": serial,
            "direct_configured": bool(result.get("proxy_cache_direct")),
            "automatic_resume": False,
        }
        service.state.write("network", request.request_id, result | {"error": exc.json()})
        raise
    except (CaptureError, MobileError) as exc:
        error = CoreError(exc.code, "conflict", target={"device_id":device_id,
                          "serial":serial,"phase":result.get("phase"),
                          "direct_configured":bool(result.get("proxy_cache_direct"))})
        service.state.write("network",request.request_id,result | {"error":error.json()})
        raise error from None
    except RuntimeFailure as exc:
        raise CoreError(str(exc), "conflict") from None
    finally:
        if lease:
            lease.close()
        if not session.close():
            raise CoreError("EXECUTOR_STOP_FAILED", "conflict")


def recover(service, request, step):
    try:
        return _recover(service, request, step)
    except CaptureError as exc:
        raise CoreError(exc.code, "conflict") from None
    except MobileError as exc:
        raise CoreError(exc.code, "conflict", message=exc.message) from None
    except RuntimeFailure as exc:
        raise CoreError(str(exc), "conflict") from None

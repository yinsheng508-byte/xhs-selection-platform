"""Private JSON-lines SDK executor. stdout is protocol only; no business state."""
import json
import os
import signal
import sys
import threading
import time

from .audit import stage


def emit(payload):
    print(json.dumps(payload, ensure_ascii=True), flush=True)


def watch_parent(parent_pid):
    # Keep the inherited device lock until this executor and its subprocesses stop.
    while os.getppid() == parent_pid:
        time.sleep(.1)
    if os.name == "nt":
        os._exit(1)
    os.killpg(os.getpgrp(), signal.SIGKILL)


def single_rpc(device, method, params=None, timeout=10):
    from uiautomator2.core import _jsonrpc_call

    left = getattr(device, "deadline", time.monotonic() + timeout) - time.monotonic()
    if left <= 0:
        raise TimeoutError()
    # Pinned 3.7.0 single-call primitive. No SDK recovery/replay of clicks.
    trace = device.__dict__.get('_stage_trace', lambda *a, **k: None)
    trace('jsonrpc.enter', method=method, left=left)
    try:
        result = _jsonrpc_call(device._dev, device._device_server_port, method, params,
                               min(timeout, left), False)
    except Exception as exc:
        trace('jsonrpc.error', method=method, exception=type(exc).__name__)
        raise
    trace('jsonrpc.return', method=method)
    return result

def read_safe_rpc(device, method, params, timeout):
    """Preserve the integrated read-only recovery; writes remain single-attempt."""
    from uiautomator2.exceptions import HTTPError, UiAutomationNotConnectedError

    try:
        return single_rpc(device, method, params, timeout)
    except (HTTPError, UiAutomationNotConnectedError):
        if (method not in {"deviceInfo", "dumpWindowHierarchy"}
                or getattr(device, "read_recovery_used", False)):
            raise
        if time.monotonic() >= device.deadline:
            raise TimeoutError() from None
        device.read_recovery_used = True
        device.stop_uiautomator()
        device.start_uiautomator()
        return single_rpc(device, method, params, timeout)



def main():
    threading.Thread(target=watch_parent, args=(os.getppid(),), daemon=True).start()
    native = len(sys.argv) > 3 and sys.argv[3] == "--native"
    try:
        if native:
            from types import SimpleNamespace
            device = SimpleNamespace()
        else:
            import uiautomator2 as u2
            class SingleAttemptDevice(u2.Device):
                def jsonrpc_call(self, method, params=None, timeout=10):
                    return read_safe_rpc(self, method, params, timeout)
            device = SingleAttemptDevice(sys.argv[1])
        emit({"ready": True})
    except Exception:  # noqa: BLE001 - process boundary must emit a sanitized error
        emit({"ready": False})
        return
    for line in sys.stdin:
        request = {}
        try:
            request = json.loads(line)
            if request["op"] == "executor.shutdown" and not native:
                device.stop_uiautomator(wait=True)
                emit({"data": {"stopped": True}})
                return
            if native and request["op"] not in {"app.stop", "app.launch"}:
                from .protocol import MobileError
                raise MobileError("INVALID_PAYLOAD", "Native lifecycle only", "validation")
            device.deadline = request["deadline"]
            from .driver import execute
            def trace(name, _request=request, **fields):
                stage(name, rpc_id=_request.get('rpc_id'), op=_request['op'], **fields)
            device._stage_trace = trace
            trace('rpc.received', left=device.deadline-time.monotonic())
            emit({"data": execute(device, sys.argv[2], sys.argv[1], request["op"],
                                  request["params"], emit, audit=trace)})
        except Exception as exc:  # noqa: BLE001 - SDK exceptions never escape over IPC
            context = request if isinstance(request, dict) else {}
            stage('driver.error', rpc_id=context.get('rpc_id'), op=context.get('op'), exception=type(exc).__name__)
            from .protocol import MobileError
            err = exc if isinstance(exc, MobileError) else MobileError(
                "TRANSPORT_FAILED", "Device operation failed", "device")
            emit({"error": err.payload()})


if __name__ == "__main__":
    main()

"""Optional mitmproxy child. All runtime inputs live in an owned private run directory."""

import asyncio
import logging
import re
import sys
import time
from pathlib import Path

from xhs_platform.mobile.shops.models import SHOP_HOSTS, parse_context

from .adapter import Adapter
from .hook import Hook
from .ipc import Control
from .models import SEARCH_HOSTS, CaptureError, valid_time
from .processing import HookProcessor
from .proxy import atomic_json, read_private_json


def lease_deadline(value, scope_until):
    if not valid_time(value) or value <= time.time():
        raise CaptureError("lease_invalid", "validation")
    deadline = min(value, scope_until)
    if deadline <= time.time():
        raise CaptureError("lease_invalid", "conflict")
    return deadline


async def run(directory):
    config = read_private_json(directory / "config.json")
    notes = config["context"].get("page_type") == "search_notes_results"
    comments = config["context"].get("page_type") == "note_comments"
    adapter_type, hook_type = Adapter, Hook
    if notes:
        from xhs_platform.mobile.notes.capture import NoteAdapter, NoteHook
        from xhs_platform.mobile.notes.models import NoteContext

        adapter_type, hook_type = NoteAdapter, NoteHook

    if comments:
        from xhs_platform.mobile.comments.capture import CommentAdapter, CommentContext, CommentHook

        adapter_type, hook_type = CommentAdapter, CommentHook

    def parse_capture_context(value):
        if comments:
            return CommentContext(**value)
        return NoteContext(**value) if notes else parse_context(value)

    context = parse_capture_context(config["context"])
    closing = directory / "closing.json"
    until = [config["lease_valid_until"]]
    current = [context]
    failure = [None]
    adapter = adapter_type(
        lambda ctx: ctx == current[0] and not failure[0] and not closing.exists() and time.time() < until[0],
        evidence_root=config["evidence_root"],
    )
    adapter.coordinator.instance_id = config["instance_id"]
    hook = hook_type(adapter, context.device_id)

    def fail(reason):
        failure[0] = failure[0] or reason

    processing = HookProcessor(hook, fail)

    def dispatch(method, payload):
        if method == "probe":
            return {"instance_id": config["instance_id"], "alive": adapter.sidecar_alive,
                    "healthy": processing.healthy() and not failure[0]
                    and not closing.exists() and time.time() < min(until[0], config["scope_until"])}
        if failure[0] and method not in {"close", "diagnostics"}:
            if method == "status":
                return {"last_error": failure[0], "session_ready": False}
            raise CaptureError(failure[0].removeprefix("CAPTURE_"))
        if method == "begin":
            next_context = parse_capture_context(payload["context"])
            if next_context.device_id != context.device_id:
                raise CaptureError("device_unproven", "conflict")
            deadline = lease_deadline(payload["lease_valid_until"], config["scope_until"])
            current[0] = next_context
            until[0] = deadline
            return adapter.begin(
                next_context,
                restore=payload.get("restore", False),
                generation_base=payload.get("generation_base", 0),
                prepare_seconds=max(0, min(600, config["scope_until"] - time.time())),
            )
        if method == "renew":
            until[0] = lease_deadline(payload["lease_valid_until"], config["scope_until"])
            return {"lease_valid_until": until[0]}
        if method == "confirm":
            return adapter.confirm_position(context.device_id, payload["capture_session_id"])
        if method == "action_hint":
            if payload.get("origin") not in {"fresh", "prefetch", "unknown"}:
                raise CaptureError("invalid_origin", "validation")
            hook.origin = payload["origin"]
            return {"origin": hook.origin}
        if method == "status":
            return adapter.status(context.device_id)
        if method == "pull":
            return adapter.buffer.pull_events(
                parse_capture_context(payload["context"]),
                limit=payload.get("limit", 50),
                cursor=payload.get("cursor"),
            )
        if method == "ack":
            return adapter.buffer.ack(parse_capture_context(payload["context"]), payload["event_ids"])
        if method == "release":
            return adapter.buffer.release(parse_capture_context(payload["context"]), payload["event_ids"])
        if method == "diagnostics":
            return {"events": list(adapter.buffer.diagnostics)}
        if notes and method == "select_detail":
            return adapter.select_detail(context.device_id, payload["note_id"])
        if notes and method == "confirm_detail":
            return adapter.confirm_detail(payload["note_id"])
        if method == "close":
            adapter.close(context.device_id)
            return {"closed": True}
        raise CaptureError("unsupported_control", "validation")

    # Imports stay inside the optional process; parser/base environment needs no mitmproxy.
    from mitmproxy import options
    from mitmproxy.tools.dump import DumpMaster

    logging.disable(logging.CRITICAL)
    opts = options.Options(
        listen_host="127.0.0.1",
        listen_port=config["port"],
        confdir=config["confdir"],
        ssl_insecure=False,
    )
    master = DumpMaster(opts, with_termlog=False, with_dumper=False)
    master.options.update(
        allow_hosts=(
            [r"^(so|edith)\.(xiaohongshu|rnote)\.com:443$"] if notes
            else [r"^edith\.(xiaohongshu|rnote)\.com:443$"] if comments
            else ["^" + re.escape(host) + ":443$" for host in sorted(SHOP_HOSTS)]
            if context.page_type == "shop_detail"
            else ["^" + re.escape(host) + ":443$" for host in sorted(SEARCH_HOSTS)]
        ),
        stream_large_bodies="4m",
        connection_strategy="lazy",
        block_global=True,
    )
    control = Control(directory / "control.sock", dispatch, authkey=config.get("control_key"))
    control.start()
    master.addons.add(processing)

    class Health:
        def running(self):
            adapter.sidecar_alive = adapter.proxy_ready = True

        def done(self):
            adapter.sidecar_alive = adapter.proxy_ready = False

    master.addons.add(Health())

    async def heartbeat():
        while time.time() < config["scope_until"]:
            if not processing.healthy():
                fail("CAPTURE_PROCESSING_TIMEOUT")
            await asyncio.to_thread(atomic_json,
                directory / "health.json",
                {
                    "instance_id": config["instance_id"],
                    "ready": adapter.sidecar_alive and not failure[0],
                    "heartbeat_at": time.time(),
                },
            )
            if closing.exists():
                adapter.close(context.device_id)
            await asyncio.sleep(0.5)
        adapter.close(context.device_id)
        master.shutdown()

    pulse = asyncio.create_task(heartbeat())
    try:
        await master.run()
    finally:
        pulse.cancel()
        processing.close()
        adapter.close(context.device_id)
        control.stop()
        atomic_json(
            directory / "health.json",
            {"instance_id": config["instance_id"], "ready": False, "heartbeat_at": time.time()},
        )


def main():
    try:
        asyncio.run(run(Path(sys.argv[1])))
    except CaptureError as error:
        sys.stderr.write(f"CAPTURE_SIDECAR_FAILED:{error.code}\n")
        return 1
    except (OSError, ValueError):
        sys.stderr.write("CAPTURE_SIDECAR_FAILED:LOCAL_RUNTIME_ERROR\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

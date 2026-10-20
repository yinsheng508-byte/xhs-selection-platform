"""Wait for an in-flight first page; an explicit refresh gets a new capture binding."""

import time
from dataclasses import asdict

from xhs_platform.contracts.core import CoreError
from xhs_platform.mobile.capture.runtime import wait_active


def activate(
    manager, context, binding, pub, lease, budget, scope, refresh, *, recovery_deadline=None
):
    def deadline():
        now = time.monotonic()
        return min(
            scope, now + 8, now + budget.remaining_seconds(), recovery_deadline or float("inf")
        )

    try:
        wait_active(manager, deadline(), check=lease.check, cancel=lease.cancel)
    except CoreError as exc:
        if exc.error.code != "CAPTURE_ACTIVATION_TIMEOUT":
            raise
        lease.check()
        # A PROBING snapshot is not evidence of cache. Only after a bounded wait do
        # one normal refresh, invalidating old stamps before the UI can request a new search.
        binding = manager.call(
            "begin",
            {
                "context": asdict(context),
                "lease_valid_until": lease.deadline,
                "generation_base": binding["generation"],
            },
        )
        pub.state.update(generation=binding["generation"], phase="refreshing_search")
        pub.state["activation"] = {
            "reason": "first_page_wait_expired",
            "refresh_generation": binding["generation"],
        }
        pub.checkpoint(
            {
                "device_id": context.device_id,
                "capture_session_id": binding["capture_session_id"],
                "generation": binding["generation"],
                "keyword_id": lease.shard["payload_json"]["keyword_id"],
                "sort_type": context.sort_type,
            }
        )
        manager.call("action_hint", {"origin": "fresh"})
        refresh()
        manager.call("confirm", {"capture_session_id": binding["capture_session_id"]})
        wait_active(manager, deadline(), check=lease.check, cancel=lease.cancel)
    return binding

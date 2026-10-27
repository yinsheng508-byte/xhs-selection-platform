"""One serial device workflow with durable checkpoints and bounded UI triggers."""

import json
import os
import signal
import subprocess
import time
from datetime import datetime
from pathlib import Path

from xhs_platform.mobile.capture.proxy import ProxyLease

from .capture import Capture
from .device import XHS, Device
from .identity import search_user, shop_header
from .models import RankingError, counts, fan_group, now, outcome
from .qianfan import ingest_page, metric_values
from .recovery import resolved
from .store import atomic_json
from .top_goods import top_goods


def account_status(account, shop):
    values = metric_values(account)
    required = ("notePayGmvRange", "noteReadCntRange", "notePayPvRateRange")
    limited = (
        len(shop["goods"]) < 3
        or any(values.get(k) in (None, "") for k in required)
        or any(g["missing_fields"] for g in shop["goods"])
    )
    return "verified_limited" if limited else "top3_ok"


def stop_orphan(directory):
    """Stop only a journaled child with the same process birth and exact run argument."""
    path = Path(directory) / "capture-child.json"
    atomic_json(Path(directory) / "capture-context.json", {"active": False})
    if not path.exists():
        return
    record = json.loads(path.read_text())
    pid = record.get("pid")
    if type(pid) is not int or pid < 2:
        raise RankingError("CAPTURE_CHILD_OWNERSHIP_UNKNOWN", human=True)
    birth = subprocess.run(
        ["ps", "-p", str(pid), "-o", "lstart="], capture_output=True, text=True, check=False
    )
    if birth.returncode:
        return
    command = subprocess.check_output(["ps", "-p", str(pid), "-o", "command="], text=True)
    if birth.stdout.strip() != record.get("start"):
        return  # PID reused: this is not our process; never signal it.
    if "xhs_platform.mobile.rankings.capture" not in command or str(directory) not in command:
        raise RankingError("CAPTURE_CHILD_OWNERSHIP_UNKNOWN", human=True)
    os.kill(pid, signal.SIGTERM)
    for _ in range(30):
        check = subprocess.run(
            ["ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True, check=False
        )
        if check.returncode or check.stdout.strip().startswith("Z"):
            return
        time.sleep(0.1)
    raise RankingError("CAPTURE_CHILD_STOP_UNKNOWN", human=True)


class Runner:
    def __init__(
        self, store, *, device_factory=Device, capture_factory=Capture, proxy_factory=ProxyLease
    ):
        self.store, self.run = store, store.load()
        self.device_factory, self.capture_factory, self.proxy_factory = (
            device_factory,
            capture_factory,
            proxy_factory,
        )
        self.device, self.capture, self.proxy = None, None, None

    def save(self):
        self.store.save(self.run)

    def progress(self):
        print(
            json.dumps(
                {
                    "run_id": self.run["run_id"],
                    "stage": self.run["stage"],
                    "counts": counts(self.run),
                },
                ensure_ascii=False,
            ),
            flush=True,
        )

    def stopped(self):
        return (self.store.directory / "stop").exists()

    def stage(self, stage, **targets):
        if self.stopped():
            raise RankingError("STOP_REQUESTED")
        self.run["stage"] = stage
        self.run["current_target"] = targets
        self.save()
        self.capture.begin(stage, **targets)

    def event(self, kind, timeout=18, platform_page=None):
        event = self.capture.wait(kind, timeout, platform_page=platform_page)
        ref = self.store.evidence(event)
        self.run["latest_evidence"] = ref
        self.save()
        return event, ref

    def collect_rankings(self):
        if self.run["snapshot"]["actual_scope_complete"]:
            return
        self.stage("ranking")
        self.device.goto_rank()
        idle_swipes = 0
        window_rechecked = False
        event, ref = self.event("ranking", 25)
        while True:
            page = event["request"]["params"].get("pageNo")
            size = event["request"]["params"].get("pageSize")
            try:
                changed, invalid = ingest_page(self.run["snapshot"], event["body"], page, ref, size)
            except RankingError as error:
                if error.code != "RANK_WINDOW_RECHECK_REQUIRED" or window_rechecked:
                    raise
                window_rechecked = True
                self.stage("ranking")
                self.device.goto_rank()
                event, ref = self.event("ranking", 25)
                continue
            self.save()
            if invalid:
                raise RankingError("FANS_FORMAT_CHANGED", details={"user_ids": invalid})
            if changed:
                idle_swipes = 0
                self.progress()
            if self.run["snapshot"]["actual_scope_complete"]:
                resolved(self.run, "ranking")
                return
            # A 10-account native page spans several screens. No packet after a
            # single scroll is normal, not an error or an inferred EOF.
            for _ in range(12):
                self.device.swipe()
                try:
                    event, ref = self.event("ranking", 0.6)
                    break
                except RankingError as error:
                    if error.code != "RESPONSE_TIMEOUT":
                        raise
                    idle_swipes += 1
            else:
                raise RankingError("RANK_PAGINATION_STALLED", details={"swipes": idle_swipes})

    def collect_account(self, account):
        uid = account["userId"]
        resolution = self.run["resolutions"].setdefault(uid, {})
        if resolution.get("status") in {"top3_ok", "verified_limited"}:
            return
        started = time.monotonic()
        if not resolution.get("profile_link"):
            self.stage("identity", user_id=uid)
            self.device.search(uid)
            event, ref = self.event("search")
            resolution.update(
                search_user(event["body"], uid),
                identity_evidence=ref,
                verified_at=now(),
                status="identity_known",
            )
            resolved(self.run, "identity")
            self.save()
        seller = resolution.get("seller_id")
        if not seller:
            self.stage("profile", user_id=uid)
            self.device.enter_shop(resolution["profile_link"])
            event, ref = self.event("header")
            request_seller = event["request"]["params"].get("seller_id")
            header = shop_header(event["body"], request_seller)
            self.capture.poll()
            others = [
                e["request"]["params"].get("seller_id")
                for e in self.capture.pending
                if e["request"]["kind"] == "header"
            ]
            if any(s != request_seller for s in others):
                raise RankingError("SHOP_IDENTITY_AMBIGUOUS")
            seller = header["seller_id"]
            resolution.update(seller_id=seller, shop_evidence=ref, status="shop_bound")
            resolved(self.run, "profile")
            existing = self.run["shops"].get(seller)
            if existing and existing.get("complete"):
                resolution.update(status=account_status(account, existing), reused_snapshot=True)
                self.save()
                self.progress()
                return
            self.run["shops"].setdefault(seller, {"header": header, "header_evidence": ref})
            self.save()
        elif self.run["shops"].get(seller, {}).get("complete"):
            resolution.update(
                status=account_status(account, self.run["shops"][seller]), reused_snapshot=True
            )
            self.save()
            return
        else:
            self.stage("profile", user_id=uid)
            self.device.open(XHS, "xhsdiscover://shop_detail?seller_id=" + seller)
            self.device.ready_shop()
            resolved(self.run, "profile")
        self.stage("sales_top3", user_id=uid, seller_id=seller)
        self.device.tap("销量")
        event, ref = self.event("goods", platform_page=0)
        p = event["request"]["params"]
        shop = self.run["shops"][seller]
        parsed = None
        for batch in range(4):
            p = event["request"]["params"]
            parsed = top_goods(
                event["body"],
                seller,
                sort_type=p.get("sort_type"),
                initial=p.get("platform_page") == 0,
                previous=parsed,
            )
            shop.update(parsed, captured_at=now(), evidence_ref=ref)
            for good in shop["goods"]:
                if not good.get("evidence_ref"):
                    good.update(evidence_ref=ref, captured_at=shop["captured_at"])
            self.save()
            if parsed["complete"]:
                break
            next_page = parsed.get("next_page")
            if next_page is None or next_page <= p["platform_page"] or batch == 3:
                raise RankingError(
                    "TOP3_EOF_UNPROVEN", details={"actual_top_k": parsed["actual_top_k"]}
                )
            # App may prefetch the next page before the first response is parsed.
            # Keep this sort action's request-time context and its pending pages;
            # the consumer still accepts only the declared exact next page.
            self.run["current_target"]["platform_page"] = next_page
            self.save()
            for _ in range(4):
                try:
                    event, ref = self.event("goods", 0.2, platform_page=next_page)
                    break
                except RankingError as error:
                    if error.code != "RESPONSE_TIMEOUT":
                        raise
                self.device.swipe()
            else:
                event, ref = self.event("goods", 3, platform_page=next_page)
        if parsed["complete"]:
            resolution.update(status=account_status(account, shop), reused_snapshot=False)
            resolved(self.run, "sales_top3")
        self.save()
        self.run["timings"][uid] = time.monotonic() - started
        self.save()
        self.progress()

    def record_failure(self, error):
        from .recovery import record_failure

        record_failure(self.run, error)

    def execute(self):
        if self.run["run_state"] == "finished":
            return self.run
        needs_access_recheck = self.run["run_state"] == "needs_human"
        started = time.monotonic()
        self.run.update(
            run_state="running",
            outcome=None,
            generation=self.run["generation"] + 1,
            stage="preflight",
        )
        self.run["cleanup"] = {"restored": False}
        self.save()
        try:
            self.device = self.device_factory(self.run["run_id"], self.run.get("device"))
            binding = self.device.acquire()
            previous = self.run.get("device")
            if previous and previous.get("apps") != binding.get("apps"):
                raise RankingError("APP_VERSION_CHANGED", human=True)
            self.run["device"] = binding
            self.save()
            if needs_access_recheck:
                self.device.verify_access()
            stop_orphan(self.store.directory)
            self.capture = self.capture_factory(
                self.store.directory, self.run["run_id"], self.run["generation"], self.stopped
            )
            port = self.capture.start()
            self.proxy = self.proxy_factory(self.device.backend, port)
            self.proxy.acquire()
            self.proxy.prepare(self.run["run_id"])
            self.proxy.activate()
            resolved(self.run, "preflight")
            self.collect_rankings()
            for account in self.run["snapshot"]["accounts"]:
                if fan_group(account.get("userFansNum")) == "low":
                    self.collect_account(account)
            self.run.update(run_state="finished", stage="report")
        except KeyboardInterrupt:
            self.run["run_state"] = "stopped"
        except RankingError as error:
            if error.code == "STOP_REQUESTED":
                self.run["run_state"] = "stopped"
            else:
                self.record_failure(error)
        except Exception as error:  # noqa: BLE001 -- workflow boundary checkpoints every unexpected error
            self.record_failure(
                RankingError(
                    getattr(error, "code", "UNEXPECTED_WORKFLOW_ERROR"),
                    human=getattr(error, "category", None) == "conflict",
                    details={"type": type(error).__name__},
                )
            )
        finally:
            cleanup = {"restored": False, "child_exited": self.capture is None}
            try:
                if self.capture:
                    atomic_json(self.store.directory / "capture-context.json", {"active": False})
                cleanup["restored"] = (
                    self.proxy.recover() if self.proxy and self.proxy.record else True
                )
                if self.proxy:
                    cleanup["proxy_after"] = self.device.backend.read()
                    cleanup["reverse_after"] = self.device.backend.reverse(self.proxy.port)
            except Exception:  # noqa: BLE001 -- cleanup must continue to child and device release
                cleanup.update(restored=False, error="CLEANUP_OWNERSHIP_UNKNOWN")
                self.run["run_state"] = "needs_human"
            finally:
                if self.capture:
                    try:
                        cleanup["child_exited"] = self.capture.close()
                    except Exception:  # noqa: BLE001 -- unknown child exit requires human reconciliation
                        cleanup["child_exited"] = False
                        self.run["run_state"] = "needs_human"
                if self.proxy:
                    self.proxy.close()
                if self.device:
                    try:
                        self.device.close(preserve=not cleanup["restored"])
                        cleanup["device_released"] = True
                    except Exception:  # noqa: BLE001 -- retain unknown device ownership for human review
                        cleanup.update(restored=False, device_released=False)
                        self.run["run_state"] = "needs_human"
                self.run["cleanup"] = cleanup
                if not cleanup["child_exited"]:
                    cleanup["restored"] = False
                if self.run["incidents"]:
                    self.run["incidents"][-1]["cleanup"] = cleanup
                    atomic_json(
                        self.store.directory / "recovery-receipt.json", self.run["incidents"][-1]
                    )
                self.run["timings"]["active_code_seconds"] = (
                    self.run["timings"].get("active_code_seconds", 0) + time.monotonic() - started
                )
                self.run["timings"]["wall_seconds"] = (
                    datetime.fromisoformat(now()) - datetime.fromisoformat(self.run["created_at"])
                ).total_seconds()
                if self.run["run_state"] == "finished":
                    self.run["outcome"] = outcome(self.run)
                else:
                    self.run["outcome"] = "partial" if counts(self.run)["R"] else "failed"
                self.save()
        return self.run

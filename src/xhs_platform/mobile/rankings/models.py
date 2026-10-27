"""Small, JSON-compatible workflow contracts."""

from datetime import UTC, datetime

from . import VERSION


def now():
    return datetime.now(UTC).isoformat()


class RankingError(Exception):
    def __init__(self, code, *, human=False, details=None):
        self.code, self.human, self.details = code, human, details or {}
        super().__init__(code)


def new_run(run_id):
    return {
        "run_id": run_id,
        "created_at": now(),
        "updated_at": now(),
        "run_state": "created",
        "stage": "preflight",
        "outcome": None,
        "params": {"device": "emulator-1", "limit": 200, "fans_lt": 2000, "top_k": 3},
        "rule_version": VERSION,
        "generation": 0,
        "device": None,
        "snapshot": {
            "pages": {},
            "accounts": [],
            "declared_total": None,
            "actual_scope_complete": False,
            "requested_count_met": False,
            "snapshot_quality": "observed_window",
            "started_at": None,
            "finished_at": None,
            "scope": "当前登录千帆账号的市场/同行范围",
        },
        "resolutions": {},
        "shops": {},
        "incidents": [],
        "faults": {},
        "cleanup": {"restored": False},
        "timings": {},
        "stop_requested": False,
        "implementation_history": [],
        "exports": [],
    }


def fan_group(value):
    if type(value) is int and value >= 0:
        return "low" if value < 2000 else "excluded"
    return "unknown"


def counts(run):
    rows = run["snapshot"]["accounts"]
    low = [r for r in rows if fan_group(r.get("userFansNum")) == "low"]
    resolved = [run["resolutions"].get(r["userId"], {}) for r in low]
    ok = sum(r.get("status") == "top3_ok" for r in resolved)
    limited = sum(r.get("status") == "verified_limited" for r in resolved)
    failed = sum(r.get("status") == "technical_failed" for r in resolved)
    goods_rows = sum(
        len(run["shops"].get(r.get("seller_id"), {}).get("goods", [])) for r in resolved
    )
    return {
        "R": len(rows),
        "L": len(low),
        "H": sum(fan_group(r.get("userFansNum")) == "excluded" for r in rows),
        "F": sum(fan_group(r.get("userFansNum")) == "unknown" for r in rows),
        "top3_ok": ok,
        "verified_limited": limited,
        "technical_failed": failed,
        "pending": len(low) - ok - limited - failed,
        "U": len(run["shops"]),
        "goods_rows": goods_rows,
        "unique_shop_goods": sum(len(s.get("goods", [])) for s in run["shops"].values()),
        "cache_hits": sum(bool(r.get("reused_snapshot")) for r in resolved),
    }


def outcome(run):
    c = counts(run)
    if not c["R"] and not run["snapshot"]["actual_scope_complete"]:
        return "failed"
    if (
        not run["snapshot"]["actual_scope_complete"]
        or c["F"]
        or c["pending"]
        or c["technical_failed"]
        or not run["cleanup"].get("restored")
    ):
        return "partial"
    if not run["snapshot"]["requested_count_met"] or c["verified_limited"]:
        return "completed_with_limits"
    return "completed"

"""Rank pages and strict coverage, independent of navigation and network."""

import hashlib
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from xhs_platform.catalog.links import identity

from .identity import successful
from .models import RankingError, fan_group, now

METRICS = {
    "notePayGmvRange": "成交金额区间",
    "noteReadCntRange": "阅读区间",
    "notePayPvRateRange": "支付转化率区间",
    "noteItemClickPvRateRange": "商品点击率区间",
}


def fingerprint(rows):
    stable = [
        {k: r.get(k) for k in ("rank", "userId", "userFansNum", "topDataMetrics")} for r in rows
    ]
    return hashlib.sha256(
        json.dumps(stable, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def window_id(at):
    return (
        (datetime.fromisoformat(at).astimezone(ZoneInfo("Asia/Shanghai")) - timedelta(hours=10))
        .date()
        .isoformat()
    )


def ingest_page(snapshot, body, page, evidence_ref, page_size=10, *, observed_at=None):
    successful(body)
    data = body.get("data", {})
    total, rows = data.get("total"), data.get("dataList")
    if type(page) is not int or not 1 <= page <= 20 or page_size != 10:
        raise RankingError("RANK_PAGE_INVALID")
    if type(total) is not int or total < 0 or not isinstance(rows, list) or len(rows) > 10:
        raise RankingError("RANK_STRUCTURE_CHANGED")
    at = observed_at or now()
    window = window_id(at)
    if page != 1 and snapshot.get("head_window") not in (None, window):
        raise RankingError("RANK_WINDOW_RECHECK_REQUIRED")
    old_total = snapshot.get("declared_total")
    if old_total is not None and old_total != total:
        raise RankingError("RANK_TOTAL_CHANGED")
    clean_rows, invalid_fans = [], []
    for row in rows:
        rank, uid = row.get("rank"), row.get("userId")
        if (
            type(rank) is not int
            or not (page - 1) * 10 < rank <= min(page * 10, total)
            or not identity(uid)
            or not isinstance(row.get("topDataMetrics"), list)
        ):
            raise RankingError("RANK_ROW_INVALID")
        selected = {
            k: row.get(k)
            for k in (
                "rank",
                "userId",
                "userNickname",
                "userFansNum",
                "userAvatar",
                "topDataMetrics",
                "isLiving",
                "liveId",
            )
        }
        value = row.get("userFansNum")
        if value is not None and (type(value) is not int or value < 0):
            invalid_fans.append(uid)
        selected.update(fan_group=fan_group(value), evidence_ref=evidence_ref)
        clean_rows.append(selected)
    digest = fingerprint(clean_rows)
    prior = snapshot["pages"].get(str(page))
    if prior:
        if prior["fingerprint"] != digest:
            raise RankingError("RANK_PAGE_CHANGED")
        if page == 1:
            snapshot.update(head_window=window, head_verified_at=at)
        return False, invalid_fans
    by_rank = {r["rank"]: r for r in snapshot["accounts"]}
    by_id = {r["userId"]: r for r in snapshot["accounts"]}
    for row in clean_rows:
        if row["rank"] in by_rank or row["userId"] in by_id:
            raise RankingError("RANK_ID_CONFLICT")
        by_rank[row["rank"]] = row
        by_id[row["userId"]] = row
    snapshot["declared_total"] = total
    snapshot["accounts"] = sorted(by_rank.values(), key=lambda r: r["rank"])
    snapshot["pages"][str(page)] = {"fingerprint": digest, "evidence_ref": evidence_ref, "at": at}
    if page == 1:
        snapshot.update(head_window=window, head_verified_at=at)
    count = len(snapshot["accounts"])
    target = min(200, total)
    complete = count == target and [r["rank"] for r in snapshot["accounts"]] == list(
        range(1, target + 1)
    )
    snapshot.update(actual_scope_complete=complete, requested_count_met=complete and count == 200)
    snapshot["started_at"] = snapshot.get("started_at") or now()
    if complete:
        snapshot["finished_at"] = now()
    return True, invalid_fans


def metric_values(account):
    return {
        row.get("metricKey"): row.get("metricValue")
        for row in account.get("topDataMetrics", [])
        if isinstance(row, dict)
    }

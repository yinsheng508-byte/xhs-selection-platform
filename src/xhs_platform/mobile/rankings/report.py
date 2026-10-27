"""Deterministic exports from one frozen result model; no network or LLM calls."""

import hashlib
import json
import subprocess
from collections import Counter
from decimal import Decimal
from pathlib import Path

from .models import counts, fan_group, now
from .qianfan import metric_values
from .store import atomic_json

SHEETS = ("运行概览", "低粉账号", "商品明细", "完整榜单", "异常与证据")


def low_accounts(run):
    return [r for r in run["snapshot"]["accounts"] if fan_group(r.get("userFansNum")) == "low"]


def price_text(good):
    if not good:
        return "未取得"
    raw = good.get("price_text")
    return (
        raw or (str(good.get("currency") or "") + str(good.get("price_decimal")))
        if raw or good.get("price_decimal") is not None
        else "缺失"
    )


def status_text(resolution, shop):
    status = resolution.get("status", "pending")
    if status == "top3_ok":
        return "完整前三"
    if status == "verified_limited":
        if shop.get("eof") == "verified" and len(shop.get("goods", [])) < 3:
            return f"实际{len(shop['goods'])}件（接口确认结束）"
        return "部分字段未返回"
    return {"pending": "待处理", "identity_known": "身份已核实", "shop_bound": "店铺已核实"}.get(
        status, status
    )


def summary(run):
    buckets = Counter(metric_values(a).get("notePayGmvRange") or "缺失" for a in low_accounts(run))
    prices = [
        Decimal(g["price_decimal"])
        for s in run["shops"].values()
        for g in s.get("goods", [])
        if g.get("price_decimal") is not None
    ]
    distribution = {"低于10元": 0, "10至不足30元": 0, "30至不足100元": 0, "100元及以上": 0}
    for p in prices:
        key = (
            "低于10元"
            if p < 10
            else "10至不足30元"
            if p < 30
            else "30至不足100元"
            if p < 100
            else "100元及以上"
        )
        distribution[key] += 1
    groups = {}
    goods_appearances = Counter()
    for a in low_accounts(run):
        seller = run["resolutions"].get(a["userId"], {}).get("seller_id")
        if seller:
            groups.setdefault(seller, []).append(
                {"rank": a["rank"], "userId": a["userId"], "nickname": a.get("userNickname")}
            )
            for g in run["shops"].get(seller, {}).get("goods", []):
                goods_appearances[(seller, g["goods_id"])] += 1
    return {
        "counts": counts(run),
        "gmv_buckets": dict(buckets),
        "price_min": str(min(prices)) if prices else None,
        "price_max": str(max(prices)) if prices else None,
        "price_sample_count": len(prices),
        "price_buckets": distribution,
        "same_shop_groups": [
            {"seller_id": seller, "accounts": accounts}
            for seller, accounts in groups.items()
            if len(accounts) > 1
        ],
        "repeated_goods": [
            {"seller_id": seller, "goods_id": gid, "account_appearances": n}
            for (seller, gid), n in goods_appearances.items()
            if n > 1
        ],
    }


def account_fields(account):
    m = metric_values(account)
    return [
        account["rank"],
        account.get("userNickname"),
        account.get("userFansNum"),
        m.get("notePayGmvRange"),
        m.get("noteReadCntRange"),
        m.get("notePayPvRateRange"),
        m.get("noteItemClickPvRateRange"),
    ]


def tables(run):
    c = counts(run)
    overview = [
        ["项目", "值"],
        ["run_id", run["run_id"]],
        ["运行状态", run["run_state"]],
        ["结果", run.get("outcome") or "interim"],
        ["请求排名数", 200],
        ["声明总数", run["snapshot"]["declared_total"]],
        ["实际范围完整", run["snapshot"]["actual_scope_complete"]],
        ["200目标满足", run["snapshot"]["requested_count_met"]],
        ["快照质量", run["snapshot"]["snapshot_quality"]],
        ["市场范围", run["snapshot"]["scope"]],
        ["榜单开始", run["snapshot"]["started_at"]],
        ["榜单结束", run["snapshot"]["finished_at"]],
        ["统计口径", "榜单近7日累计/近90日笔记；商品销量为各店当次接口展示口径"],
        ["链接说明", "网页链接按已验证商品ID派生，访问状态unchecked"],
        ["清理核实", run["cleanup"].get("restored")],
    ]
    overview += [[k, v] for k, v in c.items()]
    overview += [[k, v] for k, v in summary(run).items() if k != "counts"]
    headers = [
        "排名",
        "账号昵称",
        "账号粉丝",
        "成交金额区间",
        "阅读区间",
        "支付转化率区间",
        "商品点击率区间",
    ]
    low = [
        headers
        + [f"商品{i}{label}" for i in range(1, 4) for label in ("名称", "价格", "销量", "网页链接")]
        + ["userId", "小红书号", "店铺名称", "seller_id", "账号结果", "商品取证时间", "证据"]
    ]
    goods = [
        [
            "账号排名",
            "账号昵称",
            "userId",
            "seller_id",
            "店内名次",
            "商品名称",
            "goods_id",
            "itemId",
            "价格精确值",
            "价格原文",
            "币种",
            "价格类型",
            "销量数值",
            "销量原文",
            "销量精度",
            "原生链接",
            "网页链接",
            "链接状态",
            "图片链接",
            "字段缺失",
            "取证时间",
            "证据",
        ]
    ]
    for account in low_accounts(run):
        uid = account["userId"]
        resolution = run["resolutions"].get(uid, {})
        seller = resolution.get("seller_id")
        shop = run["shops"].get(seller, {})
        cards = shop.get("goods", [])
        row = account_fields(account)
        for position in range(3):
            g = cards[position] if len(cards) > position else None
            row += (
                [
                    g.get("title"),
                    price_text(g),
                    g.get("sales_text") or "接口未返回",
                    g.get("derived_web_url"),
                ]
                if g
                else ["未取得", "未取得", "未取得", "未取得"]
            )
        row += [
            uid,
            resolution.get("red_id"),
            shop.get("header", {}).get("name"),
            seller,
            status_text(resolution, shop),
            shop.get("captured_at"),
            shop.get("evidence_ref"),
        ]
        low.append(row)
        for g in cards:
            goods.append(
                [
                    account["rank"],
                    account.get("userNickname"),
                    uid,
                    seller,
                    g["position"],
                    g.get("title"),
                    g["goods_id"],
                    g.get("itemId"),
                    g.get("price_decimal"),
                    g.get("price_text"),
                    g.get("currency"),
                    g.get("price_type"),
                    g.get("sales_value"),
                    g.get("sales_text"),
                    g.get("sales_precision"),
                    g.get("observed_native_url"),
                    g.get("derived_web_url"),
                    g.get("link_status"),
                    g.get("image_url"),
                    ",".join(g.get("missing_fields", [])),
                    g.get("captured_at"),
                    g.get("evidence_ref"),
                ]
            )
    ranking = [headers + ["userId", "筛选结果", "头像", "直播中", "liveId", "全部指标JSON", "证据"]]
    for a in run["snapshot"]["accounts"]:
        ranking.append(
            account_fields(a)
            + [
                a["userId"],
                fan_group(a.get("userFansNum")),
                a.get("userAvatar"),
                a.get("isLiving"),
                a.get("liveId"),
                json.dumps(a.get("topDataMetrics", []), ensure_ascii=False),
                a.get("evidence_ref"),
            ]
        )
    issues = [["类型", "目标/问题", "状态/动作", "证据"]]
    for i in run["incidents"]:
        issues.append(
            [
                i["error_code"],
                json.dumps(i.get("target", {}), ensure_ascii=False),
                "resolved" if i.get("resolved") else i["next_action"],
                ",".join(i.get("evidence_refs", [])),
            ]
        )
    for a in low_accounts(run):
        r = run["resolutions"].get(a["userId"], {})
        if r.get("status") != "top3_ok":
            issues.append(
                ["账号覆盖", a["userId"], r.get("status", "pending"), r.get("shop_evidence")]
            )
    return dict(zip(SHEETS, (overview, low, goods, ranking, issues)))


def escape(value):
    return (
        str(value if value is not None else "缺失")
        .replace("|", "\\|")
        .replace("\n", " ")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def markdown(run):
    c = counts(run)
    stats = summary(run)
    parts = [
        "# 千帆低粉账号与店铺销量前三报告",
        "",
        f"运行：{run['run_id']}；状态：{run['run_state']} / {run.get('outcome') or 'interim'}。",
        f"范围：{escape(run['snapshot']['scope'])}；请求200名，实际{c['R']}名；低粉{c['L']}，粉丝不可判定{c['F']}。",
        f"榜单时间：{run['snapshot']['started_at']} 至 {run['snapshot']['finished_at']}。",
        "账号按榜单粉丝<2000筛选；商品按sales_qty接口布局顺序。榜单成交区间与商品展示销量时间口径不同，不作收入归因。网页链接为派生地址，访问unchecked。",
        "",
        "## 确定性统计",
        "",
        f"低粉账号{c['L']}个，已取得完整前三{c['top3_ok']}个，客观限制{c['verified_limited']}个，待处理{c['pending']}个。关联店铺{c['U']}家，同店复用{c['cache_hits']}次；账号视角商品{c['goods_rows']}条，店铺与商品去重后{c['unique_shop_goods']}条。",
        f"已取得展示价格{stats['price_sample_count']}个，范围{stats['price_min'] or '未知'}—{stats['price_max'] or '未知'}元；价格分布按不同店铺商品计数。",
        "",
        "| 榜单成交区间 | 低粉账号数 |",
        "|---|---:|",
    ]
    parts += [f"| {escape(k)} | {v} |" for k, v in stats["gmv_buckets"].items()]
    parts += ["", "| 商品展示价格 | 数量 |", "|---|---:|"]
    parts += [f"| {k} | {v} |" for k, v in stats["price_buckets"].items()]
    if stats["same_shop_groups"]:
        parts += ["", "同店关联账号（仅陈述当前关联，不推断同一经营人）：", ""]
        parts += [
            f"- {g['seller_id']}："
            + "、".join(f"排名{a['rank']} {escape(a['nickname'])}" for a in g["accounts"])
            for g in stats["same_shop_groups"]
        ]
    parts += [""]
    for a in low_accounts(run):
        r = run["resolutions"].get(a["userId"], {})
        s = run["shops"].get(r.get("seller_id"), {})
        m = metric_values(a)
        parts += [
            f"## 排名{a['rank']}：{escape(a.get('userNickname'))}（{a.get('userFansNum')}粉）",
            "",
            f"userId：{a['userId']}；展示小红书号：{escape(r.get('red_id'))}；结果：{status_text(r, s)}。",
            f"成交金额：{escape(m.get('notePayGmvRange'))}；阅读：{escape(m.get('noteReadCntRange'))}；支付转化率：{escape(m.get('notePayPvRateRange'))}；商品点击率：{escape(m.get('noteItemClickPvRateRange'))}。",
            f"关联店铺：{escape(s.get('header', {}).get('name'))}；seller_id：{escape(r.get('seller_id'))}；取证时间：{escape(s.get('captured_at'))}。",
            "",
            "| 店内排名 | 商品名称 | 展示价 | 销量原文 | 链接 |",
            "|---|---|---|---|---|",
        ]
        cards = s.get("goods", [])
        for i in range(3):
            g = cards[i] if len(cards) > i else None
            if g:
                parts.append(
                    f"| {i + 1} | {escape(g.get('title'))} | {escape(price_text(g))} | {escape(g.get('sales_text'))} | [网页]({g.get('derived_web_url')}) / [App]({g.get('observed_native_url')}) |"
                )
            else:
                reason = (
                    f"店铺已明确结束，实际{len(cards)}件"
                    if s.get("eof") == "verified"
                    else f"未取得：{r.get('status', 'pending')}"
                )
                parts.append(f"| {i + 1} | {escape(reason)} | — | — | — |")
        parts += ["", f"证据：{escape(s.get('evidence_ref') or a.get('evidence_ref'))}。", ""]
    parts += [
        "## 异常与限制",
        "",
        "| 事件 | 阶段 | 问题 | 处理状态 |",
        "|---|---|---|---|",
        *[
            f"| {i['incident_id']} | {escape(i['stage'])} | {escape(i['error_code'])} | {'已纠偏' if i.get('resolved') else escape(i['next_action'])} |"
            for i in run["incidents"]
        ],
        "",
        "完整排名附表、商品ID/原生链接/价格类型/精度见同包Excel与result.json；证据索引见evidence-manifest.json。",
        "",
    ]
    return "\n".join(parts)


def excel(path, data):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    book = Workbook()
    book.remove(book.active)
    for name, rows in data.items():
        sheet = book.create_sheet(name)
        for row in rows:
            safe = []
            for value in row:
                if isinstance(value, (dict, list)):
                    value = json.dumps(value, ensure_ascii=False)
                if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                    value = "'" + value
                safe.append(value)
            sheet.append(safe)
        sheet.freeze_panes = "D2" if name == "低粉账号" else "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = Font(color="FFFFFF", bold=True)
            cell.fill = PatternFill("solid", fgColor="243B53")
        for row in sheet.iter_rows(min_row=2):
            for cell in row:
                cell.alignment = Alignment(vertical="top", wrap_text=True)
                if isinstance(cell.value, str) and cell.value.startswith(
                    ("https://", "xhsdiscover://")
                ):
                    cell.hyperlink, cell.style = cell.value, "Hyperlink"
        for i, head in enumerate(rows[0], 1):
            sheet.column_dimensions[get_column_letter(i)].width = (
                42 if "名称" in head or "链接" in head else 25
            )
        for i in range(2, len(rows) + 1):
            sheet.row_dimensions[i].height = 48
    book.save(path)


def export(store):
    run = store.load()
    exports = store.directory / "exports"
    exports.mkdir(exist_ok=True, mode=0o700)
    revision = len(list(exports.iterdir())) + 1
    directory = exports / f"{revision:04}"
    directory.mkdir(mode=0o700)
    try:
        export_sha = subprocess.check_output(
            ["git", "-C", str(Path(__file__).resolve().parents[4]), "rev-parse", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        export_sha = "unknown"
    result = dict(
        run,
        export_source_sha=export_sha,
        counts=counts(run),
        summary=summary(run),
        export_at=now(),
        revision=revision,
        interim=run["run_state"] != "finished",
    )
    atomic_json(directory / "result.json", result)
    (directory / "report.md").write_text(markdown(result))
    excel(directory / "report.xlsx", tables(result))
    files = list(directory.iterdir()) + list((store.directory / "evidence").glob("*.json"))
    manifest = [
        {
            "path": str(p.relative_to(store.directory)),
            "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
        }
        for p in files
    ]
    atomic_json(
        directory / "evidence-manifest.json",
        {"run_id": run["run_id"], "revision": revision, "files": manifest},
    )
    paths = {
        key: str((directory / name).resolve())
        for key, name in (
            ("json", "result.json"),
            ("markdown", "report.md"),
            ("excel", "report.xlsx"),
            ("manifest", "evidence-manifest.json"),
        )
    }
    run["exports"].append({"revision": revision, "at": now(), "paths": paths})
    store.save(run)
    return paths

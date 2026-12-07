"""Selective UI detail reads with a fresh, unique list-card navigation binding."""

import re
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from decimal import Decimal
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit
from uuid import uuid4

from xhs_platform.contracts.core import CoreError
from xhs_platform.mobile.actions.targets import rectangle, resolve
from xhs_platform.mobile.device.protocol import MobileError


def texts(xml):
    root = ET.fromstring(xml)
    return [
        n.get("text") or n.get("content-desc")
        for n in root.iter("node")
        if n.get("text") or n.get("content-desc")
    ]


def prices(values):
    values = " ".join(values)
    return {
        str(Decimal(m).normalize()) for m in re.findall(r"[¥￥]\s*([0-9]+(?:\.[0-9]+)?)", values)
    }


def card_anchor(obs, row, all_rows):
    title, price = row.get("title"), row.get("price")
    if not title or price is None:
        return None
    matching = [
        r["goods_id"]
        for r in all_rows
        if r.get("title") == title
        and r.get("price") is not None
        and Decimal(r["price"]) == Decimal(price)
        and r.get("sales") == row.get("sales")
    ]
    if len(set(matching)) != 1:
        raise CoreError("DETAIL_IDENTITY_UNVERIFIED", "business")
    root = ET.fromstring(obs["xml"])
    parents = {child: parent for parent in root.iter() for child in parent}
    matches = [n for n in root.iter("node") if n.get("text") == title]
    if len(matches) != 1:
        return None
    node = matches[0]
    while node is not None:
        try:
            box = rectangle(node, obs["size"])
        except MobileError:
            node = parents.get(node)
            continue
        if box[2] - box[0] <= obs["size"][0] * 0.75 and box[3] - box[1] <= obs["size"][1] * 0.8:
            values = [n.get("text") or n.get("content-desc") or "" for n in node.iter("node")]
            amounts = prices(values) | {
                str(Decimal(t).normalize()) for t in values if re.fullmatch(r"\d+(?:\.\d+)?", t)
            }
            sale_text = row.get("sales_text")
            if str(Decimal(price).normalize()) in amounts and (
                not sale_text or any(sale_text in t for t in values)
            ):
                return {
                    "goods_id": row["goods_id"],
                    "title": title,
                    "price": str(price),
                    "bounds": box,
                    "observation_id": obs["observation_id"],
                    "method": "verified_card_navigation_v1",
                }
        node = parents.get(node)
    return None


def toolbar_covers_title(obs, row):
    root = ET.fromstring(obs["xml"])
    parents = {c: p for p in root.iter() for c in p}
    labels = [[n for n in root.iter("node") if n.get("text") == t] for t in ("综合", "销量")]
    target = [n for n in root.iter("node") if n.get("text") == row["title"]]
    if any(len(nodes) != 1 for nodes in labels) or len(target) != 1:
        return False
    title = rectangle(target[0], obs["size"])
    center = [(title[0] + title[2]) // 2, (title[1] + title[3]) // 2]
    node = labels[0][0]
    while node is not None:
        if labels[1][0] in list(node.iter()):
            try:
                b = rectangle(node, obs["size"])
            except MobileError:
                node = parents.get(node)
                continue
            w, h = obs["size"]
            if b[2] - b[0] >= w * 0.8 and b[3] - b[1] <= h * 0.25 and b[1] <= h * 0.3:
                return b[0] <= center[0] < b[2] and b[1] <= center[1] < b[3]
        node = parents.get(node)
    return False


def parse_detail(xml, row, anchor):
    values = texts(xml)
    visible_prices = prices(values)
    explicit_ids = set(
        re.findall(r"(?:goods[_-]?id|goodsId)\s*[:=]\s*([a-zA-Z0-9_-]+)", " ".join(values))
    )
    links = re.findall(r"https://[^\s<>]+", " ".join(values))
    url = None
    for link in links:
        parsed = urlsplit(link)
        if parsed.hostname not in (
            "www.xiaohongshu.com",
            "xiaohongshu.com",
            "www.xiaohongshu.com.cn",
        ):
            continue
        ids = parse_qs(parsed.query)
        candidate = ids.get("goods_id", ids.get("goodsId", [None]))[0]
        if candidate:
            explicit_ids.add(candidate)
        if candidate == row["goods_id"] or row["goods_id"] in parsed.path.split("/"):
            explicit_ids.add(row["goods_id"])
            url = link
    if explicit_ids and explicit_ids != {row["goods_id"]}:
        raise CoreError("DETAIL_IDENTITY_MISMATCH", "business")
    navigation_verified = bool(
        anchor
        and anchor["goods_id"] == row["goods_id"]
        and row.get("title") in values
        and str(Decimal(anchor["price"]).normalize()) in visible_prices
    )
    route = (anchor or {}).get("route_identity") or {}
    route_verified = (route.get("kind") == "goods"
                      and route.get("method") == "resumed_activity_intent_v1"
                      and route.get("platform_id") == row["goods_id"]
                      and anchor.get("goods_id") == row["goods_id"])
    if route.get("kind") == "goods" and route.get("platform_id") != row["goods_id"]:
        raise CoreError("DETAIL_IDENTITY_MISMATCH", "business")
    if not explicit_ids and not navigation_verified and not route_verified:
        raise CoreError("DETAIL_IDENTITY_UNVERIFIED", "business")
    sales_matches = re.findall(
        r"(?:已售|已卖|销量|累计售出)\s*([0-9]+(?:\.[0-9]+)?)([万千]?)(\+?)", " ".join(values)
    )
    sales, sales_text, precision = None, None, "missing"
    if len(set(sales_matches)) == 1:
        number, unit, plus = sales_matches[0]
        value = Decimal(number) * {"": 1, "千": 1000, "万": 10000}[unit]
        if value == value.to_integral_value():
            sales = str(int(value))
            sales_text = re.search(
                r"(?:已售|已卖|销量|累计售出)\s*[0-9]+(?:\.[0-9]+)?[万千]?\+?", " ".join(values)
            ).group(0)
            precision = "approximate" if unit or plus else "exact"
            if precision == "approximate" and int(sales) < 10:
                sales, precision = None, "missing"
    seller_ids = set(
        re.findall(r"(?:seller[_-]?id|sellerId)\s*[:=]\s*([a-zA-Z0-9_-]+)", " ".join(values))
    )
    discounted = {
        str(Decimal(v).normalize())
        for v in re.findall(r"到手价[¥￥]\s*([0-9]+(?:\.[0-9]+)?)", " ".join(values))
    }
    price = (
        next(iter(discounted))
        if len(discounted) == 1
        else next(iter(visible_prices))
        if len(visible_prices) == 1
        else None
    )
    ambiguous_price = bool(
        any("官方跨境平台" in value or "直送" in value for value in values)
        or (route_verified and price is not None and Decimal(price) != Decimal(anchor["price"]))
    )
    raw_text = {"sales": sales_text} if sales_text else {}
    if ambiguous_price and price is not None:
        raw_text["price"] = "page_price="+price+";currency_unverified"
        price = None
    return {
        "price_status": "currency_unverified" if ambiguous_price else "observed_page_price",
        "fields": {
            "title": row["title"] if row.get("title") in values else None,
            "price": price,
            "sales": sales,
            "goods_url": url,
            "seller_id": next(iter(seller_ids)) if len(seller_ids) == 1 else None,
        },
        "precision": {"price": "exact" if price is not None else "missing", "sales": precision},
        "raw_text": raw_text,
        "identity_method": "explicit_goods_id" if explicit_ids else
                           "resumed_activity_intent_v1" if route_verified else anchor["method"],
    }


def share_link(actions, goods_id):
    """Copy the public link only from the already verified goods detail; never send it."""
    opened = False
    try:
        actions.step("app.tap", selector={"description": "分享商品"})
        opened = True
        panel = actions.step("ui.dump")
        if panel["page"].get("surface") != "goods_share":
            raise CoreError("DETAIL_SHARE_UNVERIFIED", "business")
        actions.step(
            "app.tap", selector={"text": "复制链接", "className": "android.widget.TextView"}
        )
        opened = False
        value = actions.step("clipboard.read")["text"]
        for raw in re.findall(r"https?://[^\s<>]+", value):
            parsed = urlsplit(raw)
            if parsed.hostname not in (
                "www.xiaohongshu.com",
                "xiaohongshu.com",
                "xhslink.com",
                "www.xhslink.com",
            ):
                continue
            params = parse_qs(parsed.query)
            explicit = params.get("goods_id", params.get("goodsId", [None]))[0]
            if explicit and explicit != goods_id:
                raise CoreError("DETAIL_LINK_IDENTITY_MISMATCH", "business")
            if (
                "/goods-detail/" in parsed.path
                and parsed.path.split("/goods-detail/", 1)[1].split("/")[0] != goods_id
            ):
                raise CoreError("DETAIL_LINK_IDENTITY_MISMATCH", "business")
            # Retain public target parameters, omit tracking/authentication metadata.
            safe = {
                k: v[0]
                for k, v in params.items()
                if k in ("goods_id", "goodsId", "seller_id", "sellerId", "skuId")
            }
            return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(safe), ""))
        return None
    finally:
        if opened:
            actions.step("app.back")


class Detail:
    result_page = "search_goods_results"

    def parse(self, xml, row, anchor):
        return parse_detail(xml, row, anchor)

    def enter(self, row, event):
        # Revalidate this card's identity in G01 and again immediately before dispatch.
        # Unrelated dynamic screen text does not affect the selected card's identity.
        self.actions.step(
            "app.tap",
            selector={"text": row["title"]},
            goods_card={"row": row, "rows": event["payload"]["goods"]},
        )

    def __init__(self, actions, publisher):
        self.actions, self.pub = actions, publisher

    def collect(self, row, event, _adjusted=False):
        obs = self.actions.step("ui.dump")
        if obs["page"]["page_type"] != self.result_page:
            raise CoreError("RESULT_PAGE_LOST", "technical")
        anchor = card_anchor(obs, row, event["payload"]["goods"])
        if anchor is None:
            return {"status": "not_visible"}
        if self.result_page == "search_goods_results":
            try:
                resolve(obs["xml"], obs["size"], {"text": row["title"]})
            except MobileError as exc:
                if exc.code == "TARGET_OCCLUDED" and toolbar_covers_title(obs, row):
                    if _adjusted:
                        return {"status": "not_visible"}
                    w, h = obs["size"]
                    self.actions.step(
                        "app.swipe",
                        start=[w // 2, int(h * 0.5)],
                        end=[w // 2, int(h * 0.7)],
                        duration=0.3,
                    )
                    return self.collect(row, event, _adjusted=True)
                if exc.code == "TARGET_NOT_FOUND":
                    return {"status": "not_visible"}
                raise CoreError(exc.code, "technical") from None
        self.pub.state["detail_inflight"] = {"goods_id": row["goods_id"], "anchor": anchor}
        self.pub.save()
        entered = False
        try:
            # Preserve the trusted list identity through the selected navigation strategy.
            self.enter(row, event)
            entered = True
            self.actions.step("app.wait_for", condition={"page_type": "goods_detail"})
            detail = self.actions.step("ui.dump")
            try:
                parsed = self.parse(detail["xml"], row, anchor)
            except CoreError as exc:
                if exc.error.code != "DETAIL_IDENTITY_UNVERIFIED":
                    raise
                proof = self.actions.step("app.route_identity")
                if proof.get("kind") != "goods" or proof.get("method") != "resumed_activity_intent_v1":
                    raise
                if proof.get("platform_id") != row["goods_id"]:
                    raise CoreError("DETAIL_IDENTITY_MISMATCH", "business") from exc
                anchor = anchor | {"route_identity":proof}
                parsed = self.parse(detail["xml"], row, anchor)
            if (parsed["fields"]["goods_url"] is None
                    and parsed["identity_method"] != "resumed_activity_intent_v1"):

                parsed["fields"]["goods_url"] = share_link(self.actions, row["goods_id"])

            if parsed["fields"]["seller_id"] is None and parsed["fields"]["goods_url"]:
                params = parse_qs(urlsplit(parsed["fields"]["goods_url"]).query)
                ids = set(params.get("seller_id", []) + params.get("sellerId", []))
                if len(ids) == 1:
                    from xhs_platform.contracts.core import platform_id

                    parsed["fields"]["seller_id"] = platform_id(next(iter(ids)))
                elif len(ids) > 1:
                    raise CoreError("SHOP_IDENTITY_AMBIGUOUS", "business")

            evidence_ref = None
            if self.pub.evidence_root is not None:
                import hashlib
                from datetime import timedelta

                from xhs_platform.mobile.capture.proxy import atomic_json, private_directory

                at = datetime.now(UTC)
                path = self.pub.evidence_root / "details" / (str(uuid4()) + ".json")
                private_directory(path.parent)
                atomic_json(
                    path,
                    {
                        "goods_id": row["goods_id"],
                        "fields": parsed["fields"],
                        "raw_text": parsed["raw_text"],
                        "precision": parsed["precision"],
                        "identity_method": parsed["identity_method"],
                        "price_status":parsed.get("price_status"),
                        "anchor": anchor,
                        "activity": detail.get("after", {}),
                        "captured_at": at.isoformat(),
                    },
                )
                meta = {
                    "kind": "goods_detail_ui_projection",
                    "relative_path": path.relative_to(self.pub.evidence_root).as_posix(),
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                    "size_bytes": path.stat().st_size,
                    "captured_at": at.isoformat(),
                    "delete_after": (at + timedelta(days=7)).isoformat(),
                }
                evidence_ref = self.pub.evidence({"evidence_ref": meta})
            fields, precision = dict(parsed["fields"]), dict(parsed["precision"])
            if parsed.get("price_status") == "currency_unverified":
                # Preserve the original captured price; keep ambiguous page price
                # only in evidence/raw text, never as a comparable CNY price.
                fields.pop("price",None)
                precision.pop("price",None)
            observation = self.pub.observation(row, event)
            observation.update(
                observation_key=str(uuid4()),
                collector_type="app_detail",
                origin={
                    "agent_id": self.pub.lease.agent_id,
                    "attempt_id": str(self.pub.lease.shard["attempt_id"]),
                    "device_id": self.pub.device_id,
                },
                observed_at=datetime.now(UTC).isoformat(),
                parser_version="goods-detail-ui-1",
                fields=fields,
                precision=precision,
                raw_text=parsed["raw_text"],
                evidence_ref=evidence_ref,
            )
            # A detail link/seller may remain absent; retain a truthful incomplete marker.
            self.pub.state["detail_results"][row["goods_id"]] = {
                "status": "success",
                "identity_method": parsed["identity_method"],
                "missing": [k for k, v in parsed["fields"].items() if v is None],
            }
            self.pub.publish([observation])
            if parsed["fields"]["sales"] is None and (
                row.get("sales") is None
                or (row.get("sales_precision") == "approximate" and int(row["sales"]) < 10)
            ):
                self.pub.state["detail_results"][row["goods_id"]].update(
                    status="failed", code="SALES_UNAVAILABLE"
                )
            return self.pub.state["detail_results"][row["goods_id"]]
        finally:
            if entered:
                self.actions.step("app.back")
                self.actions.step("app.wait_for", condition={"page_type": self.result_page})
            self.pub.state.pop("detail_inflight", None)
            self.pub.save()

"""Bounded post-list seller enrichment; identities require fresh public navigation proof."""

import hashlib
import re
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qsl, urlsplit
from uuid import uuid4

from xhs_platform.catalog.links import identity, native_goods_id, native_seller_id
from xhs_platform.contracts.core import CoreError
from xhs_platform.mobile.capture.proxy import atomic_json, private_directory
from xhs_platform.mobile.goods.detail import parse_detail, texts


def resumed_identity(dump):
    """Only the top resumed ActivityRecord's own Intent; never task base/old intents."""
    empty = {"kind": None, "platform_id": None}
    if not isinstance(dump, str) or len(dump) > 1024 * 1024:
        return empty
    top = re.search(r"topResumedActivity=ActivityRecord\{([^}]+)\}", dump)
    if top:
        resumed = top[1]
    else:
        # Android 9 reports a single mResumedActivity instead.
        matches = re.findall(
            r"^\s*mResumedActivity:\s*ActivityRecord\{([^}]+)\}", dump, re.MULTILINE
        )
        resumed = matches[0] if len(matches) == 1 else ""
    if "com.xingin.xhs/" not in resumed:
        return empty
    block = re.search(
        r"\* Hist\s+#\d+: ActivityRecord\{" + re.escape(resumed) + r"\}([^*]+)", dump
    )
    if not block or "state=RESUMED" not in block[1]:
        return empty
    urls = re.findall(r"^\s*Intent \{[^\n]*\bdat=(xhsdiscover://[^\s}]+)", block[1], re.MULTILINE)
    if len(urls) != 1:
        return empty
    gid, seller = native_goods_id(urls[0]), native_seller_id(urls[0])
    if gid and "GoodsDetail" in resumed:
        return {"kind": "goods", "platform_id": gid, "method": "resumed_activity_intent_v1"}
    if seller and "ShopDetail" in resumed:
        return {"kind": "shop", "platform_id": seller, "method": "resumed_activity_intent_v1"}
    url = urlsplit(urls[0])
    if ("OtherUser" in resumed or "UserProfile" in resumed) and (
        url.scheme == "xhsdiscover" and url.netloc == "user"
        and identity(url.path.removeprefix("/"))
        and parse_qsl(url.query, keep_blank_values=True) == [("tab", "goods")]
    ):
        return {"kind": "user_profile", "platform_id": url.path[1:],
                "method": "resumed_activity_intent_v1"}
    return empty


def reconcile(pub):
    """Use same-shard committed facts, including lost-ACK recovery, before new UI actions."""
    facts = pub.center.request(
        "POST", f"/shards/{pub.lease.shard['id']}/goods-identities:read", pub.lease.auth
    )["facts"]
    queue = pub.state.setdefault("seller_queue", {})
    for gid in sorted(pub.confirmed):
        item = queue.setdefault(gid, {"status": "pending", "attempts": 0})
        fact = facts.get(gid, {})
        sellers = fact.get("seller_ids", [])
        item["list_observation_key"] = fact.get("observation_key")
        if len(sellers) > 1:
            item.update(status="conflict", code="SELLER_ID_CONFLICT")
        elif len(sellers) == 1 and item.get("status") != "conflict":
            item.update(status="succeeded", seller_id=sellers[0], method="committed_shard_fact")
            item.pop("inflight_observation", None)
        elif item["status"] == "running":
            # If a packet was prepared before enqueue, preserve its key and original observation.
            item["status"] = "pending"
    pub.save()


def _evidence(pub, gid, item, proof, seller):
    if pub.evidence_root is None:
        return None
    at = datetime.now(UTC)
    path = pub.evidence_root / "seller-completion" / (str(uuid4()) + ".json")
    private_directory(path.parent)
    atomic_json(
        path,
        {
            "goods_id": gid,
            "seller_id": seller,
            "identity_proof": proof,
            "list_observation_key": item.get("list_observation_key"),
            "observed_at": at.isoformat(),
            "method": "post_list_seller_v1",
        },
    )
    return pub.evidence(
        {
            "evidence_ref": {
                "kind": "goods_seller_identity_projection",
                "relative_path": path.relative_to(pub.evidence_root).as_posix(),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "size_bytes": path.stat().st_size,
                "captured_at": at.isoformat(),
                "delete_after": (at + timedelta(days=7)).isoformat(),
            }
        }
    )


def read_seller(actions, gid, probe_factory=None):
    if probe_factory is not None:
        with probe_factory(gid) as probe:
            return _read_seller(actions, gid, probe)
    return _read_seller(actions, gid, None)


def _read_seller(actions, gid, probe):
    actions.step("app.open")
    actions.step("app.goods", goods_id=gid)
    detail = actions.step("ui.dump")
    if (
        detail["page"]["page_type"] != "goods_detail"
        or detail["page"].get("content_state") == "network_error"
    ):
        raise CoreError("DETAIL_IDENTITY_UNVERIFIED", "business")
    proof = actions.step("app.route_identity")
    if proof.get("kind") == "goods" and proof.get("platform_id") != gid:
        raise CoreError("DETAIL_IDENTITY_MISMATCH", "business")
    if proof.get("kind") != "goods" or proof.get("platform_id") != gid:
        # Explicit visible target ID is acceptable; title/price or requested URL alone is not.
        parsed = parse_detail(detail["xml"], {"goods_id": gid}, None)
        proof = {"kind": "goods", "platform_id": gid, "method": parsed["identity_method"]}
    else:
        parsed = None
    if parsed is None:
        sellers = set(
            re.findall(
                r"(?:seller[_-]?id|sellerId)\s*[:=]\s*([a-zA-Z0-9_-]+)",
                " ".join(texts(detail["xml"])),
            )
        )
        if len(sellers) > 1:
            raise CoreError("SELLER_ID_CONFLICT", "business")
        if sellers:
            return next(iter(sellers)), proof
    if parsed and identity(parsed["fields"].get("seller_id")):
        return parsed["fields"]["seller_id"], proof
    if probe is not None:
        record = probe.read(timeout=8)
        if record is not None:
            return record["seller_id"], proof | {"seller_method": record["method"],
                "seller_probe": record}
    # The native product footer exposes a normal shop entry even when share
    # produces only a short link. Follow it only after proving the goods above;
    # the new resumed shop's own Intent must independently prove its seller.
    entries = [
        n for n in ET.fromstring(detail["xml"]).iter("node")
        if n.get("text") == "店铺" and n.get("class") == "android.widget.TextView"
    ]
    if len(entries) == 1:
        actions.step("app.tap", selector={"text": "店铺", "className": "android.widget.TextView"})
        shop = actions.step("app.wait_for", condition={"page_type": "shop_detail"})
        if shop.get("page", {}).get("content_state") == "network_error":
            raise CoreError("DETAIL_SHOP_IDENTITY_UNVERIFIED", "business")
        seller_proof = actions.step("app.route_identity")
        seller = identity(seller_proof.get("platform_id"))
        if seller_proof.get("kind") != "shop" or seller is None:
            raise CoreError("DETAIL_SHOP_IDENTITY_UNVERIFIED", "business")
        return seller, proof | {"seller_method": "goods_shop_entry_v1", "seller_proof": seller_proof}
    # Share is allowed only here: seller missing and target identity already proven.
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
        copied = actions.step("clipboard.read")["text"]
        values = []
        for raw in re.findall(r"https?://[^\s<>]+", copied):
            url = urlsplit(raw)
            if (
                url.scheme != "https"
                or url.hostname
                not in ("www.xiaohongshu.com", "xiaohongshu.com", "xhslink.com", "www.xhslink.com")
                or url.username
                or url.password
            ):
                continue
            pairs = parse_qsl(url.query, keep_blank_values=True, max_num_fields=100)
            ids = [v for k, v in pairs if k in ("goods_id", "goodsId")]
            if len(ids) > 1 or ids and ids != [gid]:
                raise CoreError("DETAIL_IDENTITY_MISMATCH", "business")
            if url.path.startswith("/goods-detail/") and url.path != "/goods-detail/" + gid:
                raise CoreError("DETAIL_IDENTITY_MISMATCH", "business")
            values.extend(v for k, v in pairs if k in ("seller_id", "sellerId"))
    finally:
        if opened:
            actions.step("app.back")

    if len(values) > 1:
        raise CoreError("SELLER_ID_CONFLICT", "business")
    seller = identity(values[0]) if len(values) == 1 else None
    return seller, proof


def complete(pub, actions, probe_factory=None):
    reconcile(pub)
    policy = pub.state["detail_policy"]
    if policy == "list_only":
        pub.state["enrichment_not_requested"] = True
        return
    pub.state["stage"] = "supplement"
    pub.checkpoint()
    for gid in sorted(pub.confirmed):
        item = pub.state["seller_queue"][gid]
        if item["status"] in ("succeeded", "conflict", "unverified", "missing"):
            continue
        pub.lease.check()
        item.update(status="running", attempts=item.get("attempts", 0) + 1)
        pub.save()
        try:
            observation = item.get("inflight_observation")
            if observation and observation["origin"]["attempt_id"] != str(
                pub.lease.shard["attempt_id"]
            ):
                # Committed old packets were reconciled above. An observation never enqueued must be freshly observed.
                item.pop("inflight_observation", None)
                observation = None
            if observation is None:
                seller, proof = read_seller(actions, gid, probe_factory)
                if not seller:
                    item.update(status="missing", code="SELLER_ID_MISSING")
                    pub.checkpoint()
                    continue
                expected = pub.lease.shard["payload_json"].get("seller_id")
                if expected and seller != expected:
                    raise CoreError("SELLER_ID_CONFLICT", "business")
                payload = pub.lease.shard["payload_json"]
                source = (
                    {"source_type": "shop_collection", "source_ref": expected}
                    if expected
                    else {
                        "source_type": "keyword_search",
                        "source_ref": str(payload["keyword_id"]),
                        "keyword_id": payload["keyword_id"],
                        "sort_type": payload.get("sort_type", "general"),
                    }
                )
                observation = {
                    "observation_key": str(uuid4()),
                    "entity_type": "goods",
                    "entity_platform_id": gid,
                    "collector_type": "app_detail",
                    "origin": {
                        "agent_id": pub.lease.agent_id,
                        "attempt_id": str(pub.lease.shard["attempt_id"]),
                        "device_id": pub.device_id,
                    },
                    "observed_at": datetime.now(UTC).isoformat(),
                    "parser_version": "goods-seller-ui-1",
                    "fields": {"seller_id": seller},
                    "precision": {},
                    "raw_text": {},
                    "source": source,
                    "evidence_ref": _evidence(pub, gid, item, proof, seller),
                }
                item["inflight_observation"] = observation
                pub.save()
            pub.publish([observation])
            item.update(
                status="succeeded",
                seller_id=observation["fields"]["seller_id"],
                method="post_list_detail",
            )
            item.pop("inflight_observation", None)
            pub.checkpoint()
        except CoreError as exc:
            if exc.error.category != "business" or exc.error.code.endswith("BUDGET"):
                raise
            item.update(
                status="conflict"
                if "CONFLICT" in exc.error.code or "MISMATCH" in exc.error.code
                else "unverified",
                code=exc.error.code,
            )
            pub.checkpoint()
            # An unverified landing must not be used as the next navigation starting point.
            break

"""A shop handler consumes the same bounded collector, lease and outbox lifecycle."""

import time
import os
from dataclasses import asdict

from xhs_platform.contracts.core import CoreError, digest
from xhs_platform.mobile.goods.collector import GoodsCollector
from xhs_platform.mobile.goods.detail import Detail
from xhs_platform.mobile.goods.ingestion import Publisher
from xhs_platform.mobile.goods.navigation import Actions
from xhs_platform.mobile.goods.rules import PageBook
from xhs_platform.mobile.shops.models import ShopContext


class ShopActions(Actions):
    action_timeout = 20

    def swipe(self):
        o = self.step("ui.dump")
        if o["page"]["page_type"] not in {"shop_detail", "shop_profile"} or o["page"]["content_state"] != "ready":
            raise CoreError("SHOP_PAGE_UNAVAILABLE", "technical", retryable=True)
        w, h = o["size"]
        self.step(
            "app.swipe", start=[w // 2, int(h * 0.8)], end=[w // 2, int(h * 0.35)], duration=0.4
        )
        return o


class ShopBook(PageBook):
    def key(self, event):
        c = event["context"]
        return digest(
            [c["seller_id"], c["page"], [r["goods_id"] for r in event["payload"]["goods"]]]
        )


class ShopPublisher(Publisher):
    def validate_event(self, event, binding):
        c = event.get("context") or {}
        expected = {
            "agent_id": self.lease.agent_id,
            "device_id": self.device_id,
            "task_id": str(self.lease.shard["task_id"]),
            "shard_id": str(self.lease.shard["id"]),
            "attempt_id": str(self.lease.shard["attempt_id"]),
            "seller_id": self.lease.shard["payload_json"]["seller_id"],
            "capture_session_id": binding["capture_session_id"],
            "generation": binding["generation"],
        }
        if event.get("attribution_status") != "current" or any(
            c.get(k) != v for k, v in expected.items()
        ):
            raise CoreError("ATTRIBUTION_MISMATCH")
        if not event.get("request_page_key") or not event.get("payload", {}).get("page_complete"):
            raise CoreError("CAPTURE_PAGE_INCOMPLETE", "technical")
        if event["payload"].get("parse_status") != "success":
            raise CoreError("CAPTURE_PARSE_FAILED", "technical")
        if self.state.get("profile_user_id") and c.get("profile_user_id") != self.state["profile_user_id"]:
            raise CoreError("SHOP_PROFILE_IDENTITY_MISMATCH", "conflict")

    def observation(self, row, event, evidence_ref=None):
        seller = self.lease.shard["payload_json"]["seller_id"]
        if row.get("seller_id") not in (None, seller):
            raise CoreError("SHOP_IDENTITY_MISMATCH")
        fields = {
            k: row.get(v)
            for k, v in {
                "title": "title",
                "goods_url": "link",
                "seller_id": "seller_id",
                "sales": "sales",
                "price": "price",
            }.items()
        }
        if (
            fields["sales"] is not None
            and row.get("sales_precision") == "approximate"
            and int(fields["sales"]) < 10
        ):
            fields["sales"] = None
        return {
            "observation_key": digest([event["event_id"], row["goods_id"], "list"]),
            "entity_type": "goods",
            "entity_platform_id": row["goods_id"],
            "collector_type": "app_capture",
            "origin": self.origin(event),
            "observed_at": event["captured_at"],
            "parser_version": event["payload"]["parser_version"],
            "fields": fields,
            "raw_text": {
                k: row[v]
                for k, v in {"sales": "sales_text", "price": "price_text"}.items()
                if row.get(v)
            },
            "precision": {
                "sales": row.get("sales_precision", "exact")
                if fields["sales"] is not None
                else "missing",
                "price": "exact" if fields["price"] is not None else "missing",
            },
            "source": {"source_type": "shop_collection", "source_ref": seller},
            "evidence_ref": evidence_ref,
        }

    def shop_observation(self, event, evidence):
        shop = event["payload"]["shop"]
        seller = self.lease.shard["payload_json"]["seller_id"]
        if shop["seller_id"] != seller:
            raise CoreError("SHOP_IDENTITY_MISMATCH")
        fields = {
            "name": shop.get("name"),
            "shop_url": f"https://www.xiaohongshu.com/shop/{seller}",
            "sales": None if shop.get("sales") is None else str(shop["sales"]),
            "fans": None if shop.get("fans") is None else str(shop["fans"]),
        }
        return {
            "observation_key": digest([event["event_id"], seller, "shop"]),
            "entity_type": "shop",
            "entity_platform_id": seller,
            "collector_type": "app_capture",
            "origin": self.origin(event),
            "observed_at": event["captured_at"],
            "parser_version": event["payload"]["parser_version"],
            "fields": fields,
            "precision": {
                k: "exact" if fields[k] is not None else "missing" for k in ("sales", "fans")
            },
            "source": {"source_type": "shop_collection", "source_ref": seller},
            "evidence_ref": evidence,
        }


class ShopDetail(Detail):
    result_page = "shop_detail"

    def enter(self, row, event):
        self.result_page = self.pub.state.get("shop_page_type", "shop_detail")
        # Only this parser's SKU is corroborated by the observed native goods route.
        self.actions.step("app.goods", goods_id=row["goods_id"], expected_page="goods_detail")

    def parse(self, xml, row, anchor):
        value = super().parse(xml, row, anchor)
        seller = self.pub.lease.shard["payload_json"]["seller_id"]
        if value["fields"].get("seller_id") not in (None, seller):
            raise CoreError("SHOP_IDENTITY_MISMATCH")
        # The same goods detail was bound to its verified shop-list card and request seller.
        value["fields"]["seller_id"] = seller
        return value


class ShopCollector(GoodsCollector):
    requires_shop_header = True
    publisher_class = ShopPublisher
    actions_class = ShopActions
    book_class = ShopBook
    detail_class = ShopDetail
    result_page = "shop_detail"
    first_page_wait_seconds = 8

    def _enter_profile(self, actions, source_gid, user_id=None):
        actions.step("app.goods", goods_id=source_gid, expected_page="goods_detail")
        proof = actions.step("app.route_identity")
        if proof.get("kind") != "goods" or proof.get("platform_id") != source_gid:
            raise CoreError("SHOP_SOURCE_GOODS_UNVERIFIED", "business")
        actions.step("app.tap", selector={"text": "店铺", "className": "android.widget.TextView"})
        page = actions.step("app.wait_for", condition={"page_type": "shop_profile"})
        if page["page"].get("content_state") != "ready":
            raise CoreError("SHOP_PAGE_UNAVAILABLE", "technical", retryable=True)
        for _ in range(6):
            route = actions.step("app.route_identity")
            if route.get("kind") == "user_profile" and route.get("platform_id"):
                if user_id is not None and route["platform_id"] != user_id:
                    raise CoreError("SHOP_PROFILE_IDENTITY_MISMATCH", "business")
                return route["platform_id"]
            time.sleep(0.35)
        raise CoreError("SHOP_PROFILE_IDENTITY_UNVERIFIED", "business")

    def _await_first_page(self, context, binding, lease, budget, actions):
        """Never scroll page 2 before a current page-1 list and shop header exist."""
        for attempt in range(2):
            self.manager.check()
            current = set()
            until = time.monotonic() + min(self.first_page_wait_seconds, budget.remaining_seconds(),
                                                   max(0, getattr(self.manager, "scope_deadline", float("inf")) - time.monotonic()))
            while time.monotonic() < until:
                lease.check()
                status = self.manager.call("status")
                if status.get("last_error"):
                    raise CoreError(status["last_error"], "technical", retryable=True)
                events = self.manager.call("pull", {"context": asdict(context), "limit": 50})[
                    "events"
                ]
                current.update({
                    event.get("event_type")
                    for event in events
                    if event.get("attribution_status") == "current"
                    and event.get("context", {}).get("page") == "1"
                    and event.get("context", {}).get("capture_session_id")
                    == binding["capture_session_id"]
                    and event.get("request_page_key")
                })
                if (
                    status.get("session_ready")
                    and (self.result_page == "shop_profile"
                         and any(event.get("event_type") == "goods_list_parsed"
                                 and event.get("payload", {}).get("shop", {}).get("seller_id")
                                 == context.seller_id for event in events)
                         or {
                        "goods_list_parsed",
                        "shop_metadata",
                    } <= current)
                ):
                    return
                lease.cancel.wait(0.25)
            if attempt == 0 and budget.remaining_seconds() > 0:
                self.manager.call("action_hint", {"origin": "fresh"})
                if self.result_page == "shop_profile":
                    self._enter_profile(actions, self.profile_source_gid, context.profile_user_id)
                else:
                    actions.step("app.shop", seller_id=context.seller_id)
                page = actions.step("app.wait_for", condition={"page_type": self.result_page})
                if page["page"]["content_state"] == "network_error":
                    raise CoreError("SHOP_NETWORK_ERROR", "technical", retryable=True)
        raise CoreError("SHOP_FIRST_PAGE_MISSING", "technical", retryable=False)

    def _open_capture(self, pub, lease, actions, budget):
        p = lease.shard["payload_json"]
        if os.name == "nt":
            if not p.get("source_goods_ids"):
                raise CoreError("SHOP_NAVIGATION_SOURCE_REQUIRED", "business")
            return self._open_profile_capture(pub, lease, actions, budget)
        context = ShopContext(
            lease.agent_id,
            self.device_id,
            str(lease.shard["task_id"]),
            str(lease.shard["id"]),
            str(lease.shard["attempt_id"]),
            p["seller_id"],
            lease_token=lease.shard["lease_token"],
        )
        seconds = min(600, int(budget.remaining_seconds()))
        if seconds < 1:
            raise CoreError("TIME_BUDGET", "business")
        started = time.monotonic()
        self.manager = self.capture_factory(context, seconds)
        base = max(
            pub.state.get("generation", 0),
            lease.shard["execution_context_json"].get("generation", 0),
        )
        binding = self.manager.start(
            context, allow_proxy=True, lease_valid_until=lease.deadline, generation_base=base
        )
        pub.state.update(
            generation=binding["generation"], phase="entering_shop", seller_id=p["seller_id"]
        )
        pub.checkpoint(
            {
                "device_id": self.device_id,
                "capture_session_id": binding["capture_session_id"],
                "generation": binding["generation"],
                "seller_id": p["seller_id"],
                "collection_mode": "shop",
            }
        )
        manager = self.manager
        lease.on_renew = lambda until: manager.call("renew", {"lease_valid_until": until})
        actions.step("app.open")
        self.manager.call("action_hint", {"origin": "fresh"})
        actions.step("app.shop", seller_id=p["seller_id"])
        o = actions.step("app.wait_for", condition={"page_type": "shop_detail"})
        if o["page"]["content_state"] == "network_error":
            raise CoreError("SHOP_NETWORK_ERROR", "technical", retryable=True)
        manager.call("confirm", {"capture_session_id": binding["capture_session_id"]})
        self._await_first_page(context, binding, lease, budget, actions)
        pub.state["phase"] = "collecting"
        pub.save()
        return context, binding, min(started + seconds, getattr(manager, "scope_deadline", float("inf")))

    def _open_profile_capture(self, pub, lease, actions, budget):
        p = lease.shard["payload_json"]
        self.profile_source_gid = p["source_goods_ids"][0]
        self.result_page = "shop_profile"
        actions.step("app.open")
        user_id = self._enter_profile(actions, self.profile_source_gid)
        pub.state.update(shop_page_type="shop_profile", profile_user_id=user_id)
        context = ShopContext(
            lease.agent_id, self.device_id, str(lease.shard["task_id"]),
            str(lease.shard["id"]), str(lease.shard["attempt_id"]), p["seller_id"],
            profile_user_id=user_id, lease_token=lease.shard["lease_token"],
        )
        seconds = min(600, int(budget.remaining_seconds()))
        if seconds < 1:
            raise CoreError("TIME_BUDGET", "business")
        started = time.monotonic()
        self.manager = self.capture_factory(context, seconds)
        base = max(pub.state.get("generation", 0),
                   lease.shard["execution_context_json"].get("generation", 0))
        binding = self.manager.start(
            context, allow_proxy=True, lease_valid_until=lease.deadline, generation_base=base
        )
        pub.state.update(generation=binding["generation"], phase="entering_shop",
                         seller_id=p["seller_id"])
        pub.checkpoint({
            "device_id": self.device_id, "capture_session_id": binding["capture_session_id"],
            "generation": binding["generation"], "seller_id": p["seller_id"],
            "collection_mode": "shop",
        })
        manager = self.manager
        lease.on_renew = lambda until: manager.call("renew", {"lease_valid_until": until})
        manager.call("action_hint", {"origin": "fresh"})
        self._enter_profile(actions, self.profile_source_gid, user_id)
        manager.call("confirm", {"capture_session_id": binding["capture_session_id"]})
        self._await_first_page(context, binding, lease, budget, actions)
        pub.state["phase"] = "collecting"
        pub.save()
        return context, binding, min(started + seconds,
                                     getattr(manager, "scope_deadline", float("inf")))

    def _process(self, event, pub, book, binding, context, actions):
        if (event.get("event_type") == "goods_list_parsed"
                and event.get("payload", {}).get("shop")
                and not pub.state.get("shop_baseline_collected")):
            pub.validate_event(event, binding)
            evidence = pub.evidence(event)
            pub.publish([pub.shop_observation(event, evidence)])
            pub.state["shop_baseline_collected"] = True
            pub.checkpoint()
        if event.get("event_type") != "shop_metadata":
            return super()._process(event, pub, book, binding, context, actions)
        pub.validate_event(event, binding)
        evidence = pub.evidence(event)
        pub.publish(
            [pub.shop_observation(event, evidence)],
            ack=lambda: self.manager.call(
                "ack", {"context": asdict(context), "event_ids": [event["event_id"]]}
            ),
        )
        pub.state["shop_baseline_collected"] = True
        pub.checkpoint()

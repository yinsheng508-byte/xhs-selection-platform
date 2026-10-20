"""Activity-specific pacing and page yield on the existing goods collector."""

from xhs_platform.contracts.core import digest
from xhs_platform.mobile.campaign.pacing import Timing, actions_class
from xhs_platform.mobile.campaign.rules import qualifies
from xhs_platform.mobile.goods.collector import GoodsCollector
from xhs_platform.mobile.goods.rules import PageBook


class ActivityBook(PageBook):
    def __init__(self, state, target, activity):
        super().__init__(state, target)
        self.activity = activity
        self.normal_target = min(200, target)
        self.normal_seconds = min(240, activity["params"]["max_runtime_seconds"])
        self.progress = state.setdefault("activity_progress", {
            "campaign_id": activity["campaign_id"], "new_ids": [], "pages": [],
            "known_ids": [], "recent_new": [], "empty_streak": 0, "expanded": False})
        self.progress["known_ids"] = sorted(set(self.progress["known_ids"]) |
                                            set(activity.get("qualified_ids", [])))
        active = state.get("active_page", {}).get("event")
        self.restored_page = self.key(active) if active else None

    def key(self, event):
        # A newly sufficient sales/title observation is a new fact even on the same page IDs.
        return digest([super().key(event), [(r["goods_id"], r.get("sales"), r.get("title"))
                       for r in event["payload"]["goods"]]])

    def select(self, event, confirmed):
        upgrades = {r["goods_id"] for r in event["payload"]["goods"]
                    if r["goods_id"] in confirmed and r["goods_id"] not in self.progress["known_ids"]
                    and qualifies(r, self.activity["options"])}
        return super().select(event, set(confirmed) - upgrades)

    def finish(self, event, confirmed):
        key = self.key(event)
        frozen = self.state.get("active_page", {}).get("selected", [])
        committed = {r["goods_id"] for r in frozen} & set(confirmed)
        super().finish(event, confirmed)
        p = self.progress
        if key not in self.state["processed_pages"] or key in p["pages"]:
            return
        p["pages"].append(key)
        # Only rows frozen for this actual upload may add new qualification facts.
        accepted = {r["goods_id"] for r in event["payload"]["goods"]
                    if r["goods_id"] in committed and qualifies(r, self.activity["options"])}
        new = accepted - set(p["known_ids"])
        p["new_ids"] = sorted(set(p["new_ids"]) | new)
        p["known_ids"] = sorted(set(p["known_ids"]) | accepted)
        rows = event["payload"]["goods"]
        if (key != self.restored_page and event.get("stop_rule_eligible") is True
                and all(r.get("sales") is not None for r in rows)):
            p["recent_new"] = (p["recent_new"] + [len(new)])[-2:]
            p["empty_streak"] = 0 if new else p["empty_streak"] + 1
        if len(p["recent_new"]) == 2 and all(p["recent_new"]):
            p["expanded"] = True

    def stop_reason(self, confirmed):
        p = self.progress
        goal = self.activity["options"].get("total_target")
        if goal and len(p["known_ids"]) >= goal:
            return "activity_total_target_reached"
        if len(confirmed) >= self.target:
            return "target_reached"
        if p["empty_streak"] >= 3:
            return "no_new_activity_qualified_pages"
        if not p["expanded"]:
            if len(confirmed) >= self.normal_target:
                return "adaptive_normal_target"
            if self.state.get("budget", {}).get("elapsed", 0) >= self.normal_seconds:
                return "adaptive_normal_window"
        return None


class ActivityCollector(GoodsCollector):
    def __init__(self, *args, activity, **kwargs):
        super().__init__(*args, **kwargs)
        self.activity = activity
        self.actions_class = actions_class(Timing.model_validate(activity["options"].get("pacing", {})))
        self.book_class = lambda state, target: ActivityBook(state, target, activity)

    def summary(self, state, shard=None):
        value = super().summary(state, shard)
        p = state.get("activity_progress", {})
        value["pacing"] = state.get("pacing")
        value["activity"] = {"campaign_id": self.activity["campaign_id"],
            "qualified": len(p.get("known_ids", [])), "new_qualified": len(p.get("new_ids", [])),
            "expanded": p.get("expanded", False), "empty_streak": p.get("empty_streak", 0),
            "recent_new": p.get("recent_new", [])}
        return value

    def _process(self, event, pub, book, binding, context, actions):
        try:
            super()._process(event, pub, book, binding, context, actions)
        finally:
            pub.state["pacing"] = actions.pacer.snapshot()

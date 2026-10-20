"""Transparent goods qualification and request-page completion rules."""

from xhs_platform.catalog.goods_dedup import POLICY
from xhs_platform.contracts.core import CoreError, digest


def qualification(row):
    sales = row.get("sales")
    if sales is None:
        return "pending_sales"
    if int(sales) >= 10:
        return "qualified"
    return "pending_sales" if row.get("sales_precision") == "approximate" else "skip"


class PageBook:
    def __init__(self, state, target):
        self.state, self.target = state, target
        state.setdefault("processed_pages", {})
        state.setdefault("streak", 0)
        state.setdefault("eligible_pages", 0)
        state.setdefault("low_sales_ids", [])
        state.setdefault("pending_sales_ids", [])
        state.setdefault("duplicates", 0)
        state.setdefault("unfinished_pages", {})
        state.setdefault("page_confirmed_ids", [])

    def key(self, event):
        c = event["context"]
        return digest(
            [
                c["keyword_id"],
                c.get("sort_type", "general"),
                c["page"],
                [r["goods_id"] for r in event["payload"]["goods"]],
            ]
        )

    def select(self, event, confirmed):
        """Freeze the target boundary; pending-sales candidates may fill remaining places later."""
        remaining = max(0, self.target - len(confirmed))
        selected, ids = [], set()
        dual = self.state.get("goods_dedup_policy") == POLICY
        owners = self.state.setdefault("title_owners", {}) if dual else {}
        rejected = set(self.state.get("deduplicated_ids", []))
        for row in event["payload"]["goods"]:
            gid = row["goods_id"]
            if gid in ids:
                self.state["duplicates"] += 1
                continue
            ids.add(gid)
            kind = qualification(row)
            title = row.get("title")
            has_title = bool(title and title.strip())
            duplicate_title = dual and has_title and owners.get(title, gid) != gid
            if gid in confirmed or (dual and gid in rejected) or duplicate_title:
                self.state["duplicates"] += 1
                continue
            if kind == "qualified":
                if remaining == 0:
                    continue
                remaining -= 1
            if dual and has_title and kind != "skip":
                owners.setdefault(title, gid)
            selected.append(row)
        self.state["active_page"] = {
            "event": event,
            "selected": selected,
            "before": sorted(confirmed),
        }
        return selected

    def finish(self, event, confirmed):
        key = self.key(event)
        if key in self.state["processed_pages"]:
            self.state.pop("active_page", None)
            return
        if len(self.state["processed_pages"]) + len(self.state["unfinished_pages"]) >= 4096:
            raise CoreError("PAGE_LEDGER_BUDGET", "business")
        self.state["unfinished_pages"].setdefault(
            key,
            {
                "event": event,
                "before": self.state.get("active_page", {}).get("before", sorted(confirmed)),
            },
        )
        self.state.pop("active_page", None)
        self.refresh(confirmed)

    def refresh(self, confirmed):
        # Keep request order while necessary sales details remain unresolved offscreen.
        for key, item in list(self.state["unfinished_pages"].items()):
            event = item["event"]
            ids = {r["goods_id"] for r in event["payload"]["goods"]}
            unresolved = (
                ids
                & set(self.state.get("pending_sales_ids", []))
                & set(self.state.get("details", {}))
            )
            if unresolved and self.state.get("detail_policy", "legacy_inline") == "legacy_inline":
                break
            new = (
                (ids & set(confirmed)) - set(item["before"]) - set(self.state["page_confirmed_ids"])
            )
            self.state["page_confirmed_ids"] = sorted(set(self.state["page_confirmed_ids"]) | new)
            eligible = event.get("stop_rule_eligible") is True
            self.state["processed_pages"][key] = {
                "eligible": eligible,
                "new": len(new),
                "page": event["context"]["page"],
            }
            if eligible:
                self.state["eligible_pages"] += 1
                self.state["streak"] = 0 if new else self.state["streak"] + 1
            self.state["last_page_number"] = int(event["context"]["page"])
            self.state["unfinished_pages"].pop(key)

    def stop_reason(self, confirmed):
        if len(confirmed) >= self.target:
            return "target_reached"
        if (self.state["streak"] >= 3 and not self.state["unfinished_pages"]
                and not self.state.get("repositioned")):
            return "no_new_qualified_pages"
        return None

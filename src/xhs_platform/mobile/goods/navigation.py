"""Normal App navigation from current G01 observations, without stored coordinates."""

import xml.etree.ElementTree as ET

from xhs_platform.contracts.core import CoreError
from xhs_platform.mobile.actions.targets import rectangle


class Actions:
    def __init__(self, tools, lease=None, budget=None):
        self.tools, self.lease, self.budget = tools, lease, budget
        self.records = []

    def step(self, name, _popup_retry=False, **params):
        if self.lease:
            self.lease.check()
        timeout = (45 if name == "app.launch" else
                   20 if name in ("device.connect", "app.open", "app.foreground", "app.shop", "app.goods", "app.note")
                   else 10)
        timeout = getattr(self, "action_timeout", timeout)
        if self.budget:
            self.budget.before(name)
            timeout = min(timeout, self.budget.remaining_seconds())
        if self.lease:
            timeout = min(timeout, max(0.01, self.lease.deadline - __import__("time").time()))
        if getattr(self, "recovery_deadline", None) is not None:
            timeout = min(timeout, self.recovery_deadline - __import__("time").monotonic())
            if timeout <= 0:
                raise CoreError("APP_RECOVERY_TIMEOUT", "technical")
        result = self.tools.call(
            name, timeout=timeout, cancel=self.lease.cancel if self.lease else None, **params
        ).to_dict()
        self.records.append(
            {
                "action": name,
                "ok": result["ok"],
                "elapsed_ms": result["elapsed_ms"],
                "code": (result.get("error") or {}).get("code"),
                "details": (result.get("error") or {}).get("details"),
            }
        )
        if not result["ok"]:
            error = result.get("error") or {}
            if error.get("effect_state") == "unknown":
                raise CoreError("DEVICE_ACTION_UNCERTAIN", "risk",
                                target={"action": name, "details": error.get("details")})
            code = error.get("code", "MOBILE_ACTION_FAILED")
            if code == "TARGET_OCCLUDED" and name != "popup.dismiss" and not _popup_retry:
                self.step("popup.dismiss")
                return self.step(name, _popup_retry=True, **params)

            risk = (
                code in ("RISK_CHALLENGE", "AUTH_REQUIRED", "RISK_BLOCKED", "SECURITY_CHALLENGE")
                or error.get("category") == "risk"
            )
            raise CoreError(code, "risk" if risk else "technical", retryable=not risk,
                            target={"action": name, "details": error.get("details")})
        data = result["data"]
        from xhs_platform.mobile.progress import app_unresponsive
        if app_unresponsive(data):
            raise CoreError("APP_STALL_CONFIRMED", "technical", retryable=True)
        if data.get("page", {}).get("page_type") == "risk_challenge":
            raise CoreError("SECURITY_CHALLENGE", "risk")
        return data

    def refresh(self, result_page="search_goods_results"):
        observed = self.step("ui.dump")
        if observed["page"]["page_type"] != result_page:
            raise CoreError("RESULT_PAGE_LOST", "technical")
        width, height = observed["size"]
        self.step("app.swipe", start=[width//2,int(height*.3)],
                  end=[width//2,int(height*.8)],duration=.5)

    def search(self, keyword, sort="general", _returns=0, result_page="search_goods_results"):
        self.step("app.open")
        obs = self.step("ui.dump")
        page = obs["page"]["page_type"]
        if page == "home":
            # IndexActivity also hosts "My" and its own note search. Select the real home tab first.
            nodes = list(ET.fromstring(obs["xml"]).iter("node"))
            if any("EditText" in n.get("class", "") and n.get("focused") == "true" for n in nodes):
                self.step("app.back")
            self.step("app.tap", selector={"description": "首页"})
            self.step("app.tap", selector={"description": "搜索"})
        elif page in ("search_goods_results", "search_notes_results"):
            candidates = []
            for node in ET.fromstring(obs["xml"]).iter("node"):
                if (
                    node.get("class") != "android.widget.TextView"
                    or node.get("clickable") != "true"
                    or not node.get("text")
                    or node.get("text") == "搜索"
                ):
                    continue
                bounds = rectangle(node, obs["size"])
                if (
                    bounds[1] < obs["size"][1] * 0.1
                    and bounds[2] - bounds[0] > obs["size"][0] * 0.4
                ):
                    candidates.append(node.get("text"))
            if not candidates and _returns < 3:
                # A scrolled results page can hide the search field. Back is
                # safe from this recognized page and returns to search input.
                self.step("app.back")
                return self.search(keyword, sort, _returns + 1, result_page)
            if len(candidates) != 1:
                raise CoreError("SEARCH_TARGET_AMBIGUOUS", "technical")
            self.step(
                "app.tap", selector={"text": candidates[0], "className": "android.widget.TextView"}
            )
        elif page != "search_input":
            # Return only from recognized detail pages, never blindly navigate an unknown screen.
            if page not in ("goods_detail", "shop_detail", "shop_profile", "note_detail", "search_assistant"):
                raise CoreError("SEARCH_PAGE_UNKNOWN", "technical")
            if _returns >= 3:
                raise CoreError("SEARCH_RECOVERY_BUDGET", "technical")
            self.step("app.back")
            return self.search(keyword, sort, _returns + 1, result_page)
        self.step("app.wait_for", condition={"page_type": "search_input"})
        self.step("app.input", selector={"className": "android.widget.EditText"}, text=keyword)
        self.step("app.tap", selector={"text": "搜索"})
        observed = self.step("app.current_page")
        if result_page == "search_goods_results" and observed["page"]["page_type"] == "search_notes_results":
            self.step("app.tap", selector={"text": "商品", "className": "android.widget.TextView"})
        elif result_page == "search_notes_results" and observed["page"]["page_type"] == "search_goods_results":
            self.step("app.tap", selector={"text": "全部", "className": "android.widget.TextView"})
        self.step("app.wait_for", condition={"page_type": result_page})
        if result_page == "search_goods_results" and sort != "general":
            labels = {"sales": "销量", "price_asc": "价格升序", "price_desc": "价格降序"}
            obs = self.step("ui.dump")
            nodes = list(ET.fromstring(obs["xml"]).iter("node"))
            label = labels[sort]
            if sort.startswith("price") and not any(n.get("text") == label for n in nodes):
                # Price button is a visible control in the sorting toolbar, resolved by node geometry.
                choices = []
                for n in nodes:
                    if (
                        n.get("clickable") == "true"
                        and n.get("class") == "android.widget.RelativeLayout"
                    ):
                        box = rectangle(n, obs["size"])
                        if (
                            box[0] >= obs["size"][0] * 0.85
                            and obs["size"][1] * 0.1 <= box[1] < obs["size"][1] * 0.25
                        ):
                            choices.append(box)
                if len(choices) != 1:
                    raise CoreError("SORT_TARGET_AMBIGUOUS", "technical")
                b = choices[0]
                self.step(
                    "app.tap",
                    point=[(b[0] + b[2]) // 2, (b[1] + b[3]) // 2],
                    observation_id=obs["observation_id"],
                )
            self.step("app.tap", selector={"text": label, "className": "android.widget.TextView"})
            obs = self.step("ui.dump")
            if any(n.get("text") == "收起" for n in ET.fromstring(obs["xml"]).iter("node")):
                try:
                    self.step("app.tap", selector={"text": "收起"})
                except CoreError as exc:
                    if exc.error.code != "TARGET_NOT_FOUND":
                        raise
                    fresh = self.step("ui.dump")
                    if (fresh["page"]["page_type"] != result_page
                            or any(n.get("text") == "收起"
                                   for n in ET.fromstring(fresh["xml"]).iter("node"))):
                        raise
        return self.step("ui.dump")

    def swipe(self, result_page="search_goods_results"):
        obs = self.step("ui.dump")
        if obs["page"]["page_type"] != result_page:
            raise CoreError("RESULT_PAGE_LOST", "technical")
        w, h = obs["size"]
        self.step(
            "app.swipe", start=[w // 2, int(h * 0.8)], end=[w // 2, int(h * 0.35)], duration=0.4
        )
        return obs

    def home(self):
        # IndexActivity navigation remains visible on personal surfaces; normalize to 首页 explicitly.
        for _ in range(10):
            self.step("app.wait_for", condition={"package":"com.xingin.xhs"})
            obs = self.step("ui.dump")
            page = obs["page"]["page_type"]
            if page == "risk_challenge":
                return False
            if page == "home":
                nodes = list(ET.fromstring(obs["xml"]).iter("node"))
                if any(
                    "EditText" in n.get("class", "") and n.get("focused") == "true" for n in nodes
                ):
                    self.step("app.back")
                    continue
                self.step("app.tap", selector={"description": "首页"})
                return self.step("app.wait_for", condition={"page_type":"home"})["page"]["page_type"] == "home"
            self.step("app.back")
        return False

"""Observed native comment controls, with bounded normal App navigation."""

import re
import xml.etree.ElementTree as ET
from xhs_platform.contracts.core import CoreError
from xhs_platform.mobile.goods.navigation import Actions
from xhs_platform.mobile.actions.targets import rectangle


class CommentActions(Actions):
    def open_note(self, note_id):
        self.expanded_controls = set()
        self.step("app.open")
        self.step("app.note", note_id=note_id)
        obs = self.step("ui.dump")
        for node in ET.fromstring(obs["xml"]).iter("node"):
            desc = node.get("content-desc", "")
            if re.fullmatch(r"评论\s+[0-9万千.+]+", desc):
                self.step("app.tap", selector={"description": desc})
                break

    def advance(self, progress):
        obs = self.step("ui.dump")
        if obs["page"]["page_type"] != "note_detail":
            raise CoreError("COMMENT_PAGE_LOST", "technical")
        nodes = list(ET.fromstring(obs["xml"]).iter("node"))
        texts = [n.get("text", "") for n in nodes]
        # Never treat disappearance of a button as protocol completion.
        candidates = [
            n for n in nodes if re.search(r"展开.*回复|展开.*条|查看.*回复", n.get("text", ""))
        ]
        clicks = getattr(self, "expanded_controls", set())
        self.expanded_controls = clicks
        for node in candidates:
            from xhs_platform.contracts.core import digest

            value = node.get("text")
            key = digest([texts, value, node.get("bounds")])
            if key in clicks:
                continue
            from xhs_platform.mobile.device.protocol import MobileError

            try:
                bounds = rectangle(node, obs["size"])
            except MobileError:
                continue  # Retained off-screen accessibility nodes are not visible controls.
            try:
                self.step(
                    "app.tap",
                    point=[(bounds[0] + bounds[2]) // 2, (bounds[1] + bounds[3]) // 2],
                    observation_id=obs["observation_id"],
                )
            except CoreError as exc:
                if exc.error.code != "TARGET_STALE":
                    raise
                self.stale_frames = getattr(self, "stale_frames", 0) + 1
                if self.stale_frames >= 2:
                    raise
                return "reobserve"
            clicks.add(key)
            self.stale_frames = 0
            return "expand"
        w, h = obs["size"]
        self.step(
            "app.swipe", start=[w // 2, int(h * 0.80)], end=[w // 2, int(h * 0.28)], duration=0.6
        )
        return "swipe"

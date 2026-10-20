"""Use G01 evidence and existing normal navigation; no note-field OCR."""

import xml.etree.ElementTree as ET

from xhs_platform.mobile.goods.navigation import Actions


class NotesActions(Actions):
    def search(self, keyword, sort="general", _returns=0, result_page="search_notes_results"):
        return super().search(keyword, "general", _returns, "search_notes_results")

    def swipe(self):
        return super().swipe("search_notes_results")

    def refresh(self):
        obs = self.step("ui.dump")
        if obs["page"]["page_type"] != "search_notes_results":
            from xhs_platform.contracts.core import CoreError

            raise CoreError("RESULT_PAGE_LOST", "technical")
        w, h = obs["size"]
        self.step(
            "app.swipe", start=[w // 2, int(h * 0.3)], end=[w // 2, int(h * 0.8)], duration=0.5
        )

    def visible_target(self, row, all_rows):
        title = row.get("fields", {}).get("title")
        if not title or sum(r.get("fields", {}).get("title") == title for r in all_rows) != 1:
            return None
        obs = self.step("ui.dump")
        if obs["page"]["page_type"] != "search_notes_results":
            return None
        values = [
            n.get("text")
            for n in ET.fromstring(obs["xml"]).iter("node")
            if n.get("text") and n.get("text").startswith(title)
        ]
        return values[0] if len(values) == 1 else None

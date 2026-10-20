"""Small, local progress evidence; no new scheduler or persistent cursor."""

import time
import re
import xml.etree.ElementTree as ET

from xhs_platform.contracts.core import CoreError

END_LABELS = {'没有更多了', '暂无更多内容', '已经到底了', '到底了', '没有找到相关商品', '暂无相关商品', '没有找到相关商品 换个词试试吧'}


def labels(observation):
    try:
        return tuple((n.get('text') or n.get('content-desc') or '').strip()
                     for n in ET.fromstring((observation or {}).get('xml', '')).iter('node')
                     if (n.get('text') or n.get('content-desc') or '').strip())
    except ET.ParseError:
        return ()


def visible_goods_position(observation):
    """Reliable visible card content/geometry, excluding status bars and search controls."""
    obs = observation or {}
    if (obs.get('consistent') is False or obs.get('ui_error')
            or obs.get('page', {}).get('page_type') != 'search_goods_results'):
        return None
    try:
        width, height = obs['size']
        cards = []
        titles = 0
        for node in ET.fromstring(obs.get('xml', '')).iter('node'):
            raw = node.get('text') or node.get('content-desc') or ''
            text = raw.replace('\\u200b', '').replace('\u200b', '').strip()
            box = tuple(map(int, re.findall(r'-?\d+', node.get('bounds', ''))))
            if (len(box) != 4 or not text or box[2] <= box[0] or box[3] <= box[1]
                    or not 0 <= box[0] < box[2] <= width
                    or not height * .14 <= box[1] < box[3] <= height * .96):
                continue
            title = ('\u200b' in raw or '\\u200b' in raw) and len(text) >= 6
            if title or '¥' in text or text.endswith('的店'):
                cards.append((text, box))
                titles += int(title)
        return tuple(sorted(cards, key=lambda x: (x[1], x[0]))) if titles else None
    except (KeyError, TypeError, ValueError, ET.ParseError):
        return None


class ProgressWatch:
    def __init__(self, *, seconds=30, swipes=3, clock=time.monotonic):
        self.clock, self.seconds, self.minimum = clock, seconds, swipes
        self.last_page = clock()
        self.swipes = self.unchanged = 0
        self.previous = None
        self.last_ui_progress = self.last_page
        self.material_position = None

    def page(self):
        self.last_page = self.clock()
        self.swipes = self.unchanged = 0
        self.previous = None
        self.last_ui_progress = self.last_page
        self.material_position = None

    def ui_progress(self, observation):
        position = visible_goods_position(observation)
        if position is None:
            return False
        changed = position != self.material_position
        self.material_position = position
        if changed:
            self.last_ui_progress = self.clock()
        return changed

    def swiped(self, observation):
        current = labels(observation)
        self.unchanged = self.unchanged + 1 if current and current == self.previous else 0
        self.previous = current
        self.swipes += 1
        self.ui_progress(observation)

    def due(self):
        return (self.swipes >= self.minimum and self.clock() - self.last_page >= self.seconds
                and self.clock() - self.last_ui_progress >= self.seconds)

    def classify(self, observation, *, pending=False):
        page = (observation or {}).get('page', {})
        if page.get('page_type') == 'risk_challenge':
            raise CoreError('SECURITY_CHALLENGE', 'risk')
        if pending:
            return 'UPLOAD_PENDING'
        if page.get('content_state') == 'network_error':
            return 'APP_NETWORK_ERROR'
        if page.get('page_type') not in {'search_goods_results', 'search_notes_results', 'shop_detail'}:
            return 'RESULT_PAGE_LOST'
        current = labels(observation)
        if END_LABELS.intersection(current):
            return 'UI_END_REACHED'
        # The final fresh observation can advance after the last swipe's pre-observation.
        # None means keep collecting under the unchanged task budget, never a new error.
        if self.ui_progress(observation):
            return None
        if self.unchanged >= self.minimum - 1 and current and current == self.previous:
            return 'APP_STALL_SUSPECTED'
        return 'CAPTURE_NO_PROGRESS'

    def snapshot(self):
        return {'seconds_without_page': max(0, self.clock()-self.last_page),
                'seconds_without_ui_progress': max(0, self.clock()-self.last_ui_progress),
                'reliable_visible_goods': self.material_position is not None,
                'confirmed_swipes': self.swipes, 'unchanged_positions': self.unchanged}


def app_unresponsive(observation):
    """Only an Android system ANR dialog explicitly naming the target App."""
    if (observation or {}).get("after", {}).get("package") != "android":
        return False
    try:
        nodes = list(ET.fromstring(observation.get("xml", "")).iter("node"))
    except ET.ParseError:
        return False
    ids = {n.get("resource-id") for n in nodes}
    words = " ".join(n.get("text", "") for n in nodes)
    return bool(ids & {"android:id/aerr_close", "android:id/aerr_wait"}
                and "小红书" in words and ("无响应" in words or "isn't responding" in words))

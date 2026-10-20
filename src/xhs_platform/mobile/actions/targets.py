"""Resolve a unique visible node from a fresh UI tree."""
import re

from xhs_platform.mobile.device.observation import parse_ui
from xhs_platform.mobile.device.protocol import MobileError

ATTRS = {'resourceId': 'resource-id', 'text': 'text', 'description': 'content-desc',
         'className': 'class'}


def rectangle(node, size):
    match = re.fullmatch(r'\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]', node.get('bounds', ''))
    if not match:
        raise MobileError('INVALID_COORDINATES', 'Target bounds unavailable', 'validation')
    x1, y1, x2, y2 = map(int, match.groups())
    if not 0 <= x1 < x2 <= size[0] or not 0 <= y1 < y2 <= size[1]:
        raise MobileError('INVALID_COORDINATES', 'Target outside actual display', 'validation')
    return [x1, y1, x2, y2]


def point_valid(point, size):
    if (not isinstance(point, (list, tuple)) or len(point) != 2
            or any(type(n) is not int for n in point)
            or not 0 <= point[0] < size[0] or not 0 <= point[1] < size[1]):
        raise MobileError('INVALID_COORDINATES', 'Point outside actual display', 'validation')
    return point


def resolve(xml, size, selector, *, editable=False):
    if not isinstance(selector, dict) or not selector or set(selector) - ATTRS.keys():
        raise MobileError('INVALID_PAYLOAD', 'A supported explicit selector is required', 'validation')
    root = parse_ui(xml)
    parents = {c: p for p in root.iter() for c in p}
    matches = [n for n in root.iter('node') if all(n.get(ATTRS[k]) == v for k, v in selector.items())]
    if len(matches) != 1:
        code = 'TARGET_NOT_FOUND' if not matches else 'TARGET_AMBIGUOUS'
        raise MobileError(code, 'Target is not unique', 'validation')
    node = matches[0]
    rect = rectangle(node, size)
    if node.get('enabled') != 'true' or node.get('visible-to-user') == 'false':
        raise MobileError('TARGET_OCCLUDED', 'Target is disabled or hidden', 'validation')
    if editable and 'EditText' not in node.get('class', ''):
        raise MobileError('TARGET_NOT_FOUND', 'Target is not editable', 'validation')
    ancestor = node
    while ancestor is not None and ancestor.get('clickable') != 'true':
        ancestor = parents.get(ancestor)
    if not editable and (ancestor is None or ancestor.get('enabled') == 'false'):
        raise MobileError('TARGET_NOT_FOUND', 'Target has no clickable ancestor', 'validation')
    center = [(rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2]
    def behind(other):
        # Compare drawing order only at the first divergent siblings of the same tree.
        # Scrolled cards may retain bounds underneath a higher toolbar.
        def chain(n):
            out = []
            while n is not None:
                out.append(n)
                n = parents.get(n)
            return list(reversed(out))
        for target_branch, other_branch in zip(chain(node), chain(other), strict=False):
            if target_branch is other_branch:
                continue
            a, b = target_branch.get('drawing-order'), other_branch.get('drawing-order')
            return bool(a and b and a.isdecimal() and b.isdecimal() and int(b) < int(a))
        return False

    for other in root.iter('node'):
        if other is node or other in list(node.iter()) or node in list(other.iter()):
            continue
        if (other.get('clickable') != 'true' or other.get('enabled') == 'false'
                or other.get('visible-to-user') == 'false' or behind(other)):
            continue
        try:
            bounds = rectangle(other, size)
        except MobileError:
            continue
        if bounds[0] <= center[0] < bounds[2] and bounds[1] <= center[1] < bounds[3]:
            raise MobileError('TARGET_OCCLUDED', 'Another control covers the target', 'validation')
    return {'point': center, 'bounds': rect, 'text': node.get('text', '')}

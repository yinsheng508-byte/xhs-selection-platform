"""Keep only selected note detail fields from the App's own search cache."""

import re
from urllib.parse import urlsplit, urlunsplit

from .relations import from_links


def cache_projection(row, stamp, captured_at):
    identity = row.get("id")
    if not isinstance(identity, str):
        return None
    body = row.get("desc")
    if not isinstance(body, str):
        body = None
    completeness = "unknown" if isinstance(body, str) else "missing"
    if isinstance(body, str) and len(body.encode()) > 65536:
        body, completeness = None, "oversized"
    media = []
    for item in row.get("images_list", [])[:20] if isinstance(row.get("images_list"), list) else []:
        if not isinstance(item, dict):
            continue
        url = item.get("url_size_large") or item.get("url")
        if not isinstance(url, str) or len(url) > 4096:
            continue
        try:
            p = urlsplit(url)
            if p.scheme not in {"http", "https"} or not p.hostname or p.username or p.password:
                continue
            media.append(
                {
                    "kind": "video_cover" if row.get("type") == "video" else "image",
                    "url": urlunsplit((p.scheme, p.netloc, p.path, "", "")),
                    "width": item.get("width")
                    if type(item.get("width")) is int and item["width"] > 0
                    else None,
                    "height": item.get("height")
                    if type(item.get("height")) is int and item["height"] > 0
                    else None,
                }
            )
        except ValueError:
            continue
    return {
        "verified_note_id": identity,
        "body_text": body,
        "body_completeness": completeness,
        "topics": list(
            dict.fromkeys(re.findall(r"#([^#\s\[\]]{1,256})(?:\[话题\])?#?", body or ""))
        )[:50],
        "media": media,
        "goods_relations": from_links(body),
        "source_kind": "app_search_cache",
        "source_observed_at": captured_at,
        "source_request_page_key": stamp.page_key,
    }

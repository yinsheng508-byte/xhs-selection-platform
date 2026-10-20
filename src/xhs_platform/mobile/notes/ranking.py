"""Transparent task-local detail order. No long-term value score or model calls."""

import unicodedata

VERSION = "notes-detail-order-1"


def normalized(text):
    return " ".join(unicodedata.normalize("NFKC", str(text or "")).split()).lower()


def choose_details(rows, keyword, top=20, *, roots=(), focus=()):
    identities = {r["note_id"]: r for r in rows}
    focus_order = {identity: i for i, identity in enumerate(dict.fromkeys(focus))}
    keyword = normalized(keyword)
    candidates = []
    for identity, row in identities.items():
        title = normalized(row.get("fields", {}).get("title"))
        relevance = (
            2
            if keyword and keyword in title
            else 1
            if any(normalized(root) and normalized(root) in title for root in roots)
            else 0
        )
        fields = row.get("fields", {})
        interaction, order = {}, []
        for field in ("collects_count", "comments_count", "likes_count"):
            value = fields.get(field)
            interaction[field] = {
                "value": value,
                "precision": row.get("precision", {}).get(field, "missing"),
            }
            order.extend((value is None, -int(value) if value is not None else 0))
        reason = {
            "ranking_version": VERSION,
            "user_focus": identity in focus_order,
            "relevance": relevance,
            "product_signal": bool(row.get("product_signal")),
            "interaction": interaction,
            "missing_is_zero": False,
        }
        key = (
            identity not in focus_order,
            focus_order.get(identity, 0),
            -relevance,
            not bool(row.get("product_signal")),
            *order,
            identity,
        )
        candidates.append((key, identity, reason))
    candidates.sort(key=lambda c: c[0])
    return [
        {"note_id": identity, "reason": reason, "status": "pending"}
        for _, identity, reason in candidates[: max(0, min(top, len(candidates)))]
    ]


def ensure_queue(state, payload, confirmed):
    if "detail_queue" not in state:
        rows = [row for identity, row in state.get("rows", {}).items() if identity in confirmed]
        state["detail_queue"] = choose_details(
            rows,
            payload["keyword"],
            payload.get("detail_top", 20),
            roots=payload.get("keyword_roots", ()),
            focus=payload.get("focus_note_ids", ()),
        )
        state["ranking_version"] = VERSION
    return state["detail_queue"]

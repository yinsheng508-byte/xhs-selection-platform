"""Pure projections of observed App comment/preload schemas; no request replay."""

import hashlib
import json

from xhs_platform.mobile.capture.models import CaptureError
from xhs_platform.mobile.capture.parser import DEFAULTS, _check_structure
from xhs_platform.mobile.notes.codec import decode_note
from xhs_platform.mobile.notes.parser import published, quantity

from .models import Comment, CommentPage


def identity(value):
    return value if isinstance(value, str) and value.strip() and len(value) <= 256 else None


def fingerprint(value):
    return hashlib.sha256(str(value).encode()).hexdigest() if value is not None else None


def row(value, note_id, root=None):
    if (
        not isinstance(value, dict)
        or not identity(value.get("id"))
        or value.get("note_id") != note_id
    ):
        raise CaptureError("comment_identity_invalid", "validation")
    body = value.get("content")
    completeness = "complete" if isinstance(body, str) else "missing"
    if isinstance(body, str) and len(body.encode()) > 65536:
        body, completeness = None, "oversized"
    user = value.get("user") if isinstance(value.get("user"), dict) else {}
    target = value.get("target_comment") if isinstance(value.get("target_comment"), dict) else {}
    likes, likes_raw, likes_precision = quantity(value.get("like_count"))
    replies, replies_raw, replies_precision = quantity(value.get("sub_comment_count"))
    return Comment(
        comment_id=value["id"],
        note_id=note_id,
        root_comment_id=root or value["id"],
        parent_comment_id=identity(target.get("id")) if root else None,
        body_text=body,
        body_completeness=completeness,
        user_id=identity(user.get("userid") or value.get("user_id")),
        published_at=published(value.get("time")),
        likes_count=likes,
        replies_count=replies,
        replies_cursor=fingerprint(value.get("sub_comment_cursor")),
        precision={"likes_count": likes_precision, "replies_count": replies_precision},
        raw_text={
            k: v
            for k, v in (("likes_count", likes_raw), ("replies_count", replies_raw))
            if v is not None
        },
    )


def parse_data(data, note_id, *, kind="roots", root=None, page_key="page", cursor=None):
    if not isinstance(data, dict) or not isinstance(data.get("comments"), list):
        raise CaptureError("comment_schema_changed")
    if data.get("note_id") is not None and data["note_id"] != note_id:
        raise CaptureError("comment_note_mismatch", "conflict")
    if data.get("root_comment_id") is not None and data["root_comment_id"] != root:
        raise CaptureError("comment_root_mismatch", "conflict")
    rows, rejected = [], 0
    for value in data["comments"]:
        try:
            item = row(value, note_id, root)
            rows.append(item)
            if not root:
                for sub in value.get("sub_comments", []) or []:
                    rows.append(row(sub, note_id, item.comment_id))
        except (CaptureError, ValueError, TypeError):
            rejected += 1
    unique = {r.comment_id: r for r in rows}
    groups, group = [], []
    for item in unique.values():
        if group and (
            len(group) >= 50
            or sum(len(r.model_dump_json().encode()) for r in group)
            + len(item.model_dump_json().encode())
            > 220 * 1024
        ):
            groups.append(group)
            group = []
        group.append(item)
    groups.append(group)
    kwargs = dict(
        note_id=note_id,
        kind=kind,
        root_comment_id=root,
        transport_page_key=page_key,
        request_cursor=fingerprint(cursor),
        next_cursor=fingerprint(data.get("cursor")),
        has_more=data.get("has_more") if type(data.get("has_more")) is bool else None,
        reported_total=quantity(data.get("comment_count"))[0],
        reported_roots=quantity(data.get("comment_count_l1"))[0],
        parse_complete=not rejected,
        rejected_rows=rejected,
    )
    return [
        CommentPage(**kwargs, rows=g, chunk_index=i, chunk_count=len(groups))
        for i, g in enumerate(groups)
    ]


def parse_response(raw, note_id, *, encoding="identity", status=200, **kwargs):
    if status != 200:
        raise CaptureError("comment_http_failed")
    body = decode_note(raw, encoding)
    _check_structure(body, DEFAULTS)
    if body.get("success") is not True or type(body.get("code")) is not int or body["code"] != 0:
        raise CaptureError("comment_business_failed", "business")
    return parse_data(body.get("data"), note_id, **kwargs)


def parse_preload(raw, allowed, *, encoding="identity", status=200, page_key="preload"):
    if status != 200:
        raise CaptureError("comment_http_failed")
    body = decode_note(raw, encoding)
    _check_structure(body, DEFAULTS)
    if body.get("success") is not True or body.get("code") != 0:
        raise CaptureError("comment_business_failed", "business")
    result = []
    for note_id, value in body.get("data", {}).get("preload_map", {}).items():
        if note_id not in allowed or not isinstance(value, dict) or not value.get("comment_page"):
            continue
        data = json.loads(value["comment_page"])
        result.extend(parse_data(data, note_id, kind="preload", page_key=page_key + ":" + note_id))
    return result

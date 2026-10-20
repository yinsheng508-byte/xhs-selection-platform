"""Validate evidence exactly and count sets rather than model-supplied totals."""

from pathlib import Path

from xhs_platform.contracts.core import CoreError, digest
from xhs_platform.reports.runs.files import atomic_json, read_json, safe_path
from xhs_platform.reports.runs.lifecycle import run_lock
from xhs_platform.reports.runs.snapshot import verify_input
from .contracts import Assignment
from .export import comment_key


def validate(run, value):
    value = Assignment.model_validate(value).model_dump(mode="json")
    manifest = verify_input(run, require_current_skill=False)
    if value["batch_id"] not in manifest["batch_ids"]:
        raise CoreError("COMMENT_ANALYSIS_BATCH_INVALID", "validation")
    batch = read_json(safe_path(run, "input/batches/" + value["batch_id"] + ".json"))
    texts = {}
    for f in batch["fragments"]:
        texts.setdefault(f["comment_key"], []).append(f["text"])
    if len(value["reviewed"]) != len(set(value["reviewed"])) or not set(value["reviewed"]) <= set(
        texts
    ):
        raise CoreError("COMMENT_ANALYSIS_ID_INVALID", "validation")
    if len({t["key"] for t in value["themes"]}) != len(value["themes"]):
        raise CoreError("COMMENT_THEME_INVALID", "validation")
    for theme in value["themes"]:
        for e in theme["evidence"]:
            if e["comment_key"] not in value["reviewed"] or not any(
                e["quote"] in text for text in texts.get(e["comment_key"], [])
            ):
                raise CoreError("COMMENT_QUOTE_INVALID", "validation")
    return value


def save_analysis(run, value):
    run = Path(run)
    with run_lock(run):
        state = read_json(run / "run.json")
        if state["status"] in ("completed", "register_pending"):
            raise CoreError("REPORT_ALREADY_PUBLISHED", "conflict")
        value = validate(run, value)
        path = run / "analysis" / f"{value['batch_id']}.json"
        if path.exists() and digest(read_json(path)) != digest(value):
            raise CoreError("COMMENT_ANALYSIS_CONFLICT", "conflict")
        atomic_json(path, value)
        return {"batch_id": value["batch_id"], "saved": True}


def aggregate(run):
    run = Path(run)
    manifest = verify_input(run, require_current_skill=False)
    rows = {comment_key(r): r for r in read_json(run / "input/comments.json")}
    authors = {n["note_id"]: n.get("author_id") for n in read_json(run / "input/notes.json")}
    by_batch = {}
    themes = {}
    reviewed = set()
    reviewed_segments = {}
    expected = {}
    for batch_id in manifest["batch_ids"]:
        batch = read_json(run / "input/batches" / f"{batch_id}.json")
        for f in batch["fragments"]:
            expected.setdefault(f["comment_key"], set()).add((batch_id, f["segment"]))
        path = run / "analysis" / f"{batch_id}.json"
        if not path.exists():
            continue
        value = validate(run, read_json(path))
        by_batch[batch_id] = value
        for key in value["reviewed"]:
            reviewed_segments.setdefault(key, set()).update(
                (batch_id, f["segment"]) for f in batch["fragments"] if f["comment_key"] == key
            )
        for t in value["themes"]:
            old = themes.setdefault(
                t["key"],
                {
                    "key": t["key"],
                    "title": t["title"],
                    "summaries": [],
                    "suggestions": [],
                    "evidence": {},
                },
            )
            if old["title"] != t["title"]:
                raise CoreError("COMMENT_THEME_TITLE_CONFLICT", "validation")
            if t["summary"] not in old["summaries"]:
                old["summaries"].append(t["summary"])
            if t["suggestion"] and t["suggestion"] not in old["suggestions"]:
                old["suggestions"].append(t["suggestion"])
            for e in t["evidence"]:
                old["evidence"][(e["comment_key"], e["quote"])] = e
    reviewed = {k for k, parts in reviewed_segments.items() if parts == expected[k]}

    def is_author(r):
        return bool(r.get("user_id") and authors.get(r["note_id"]) == r["user_id"])

    result = []
    for t in themes.values():
        evidence = list(t.pop("evidence").values())
        keys = {e["comment_key"] for e in evidence}
        demand = keys - {k for k in keys if is_author(rows[k])}
        t.update(
            evidence=evidence,
            comment_count=len(demand),
            note_count=len({rows[k]["note_id"] for k in demand}),
            known_user_count=len({rows[k]["user_id"] for k in demand if rows[k].get("user_id")}),
            unknown_user_comments=sum(not rows[k].get("user_id") for k in demand),
            author_context_count=len(keys - demand),
            comment_keys=sorted(demand),
        )
        result.append(t)
    return {
        "collected": len(rows),
        "analyzable": len(expected),
        "reviewed": len(reviewed),
        "unprocessed": len(expected) - len(reviewed),
        "content_gaps": len(rows) - len(expected),
        "batches_total": len(manifest["batch_ids"]),
        "batches_reviewed": len(by_batch),
        "known_participants": len(
            {r["user_id"] for r in rows.values() if r.get("user_id") and not is_author(r)}
        ),
        "author_context_comments": sum(is_author(r) for r in rows.values()),
        "author_identity_unknown_notes": sum(
            not authors.get(note)
            or not any(
                r.get("user_id") == authors[note] for r in rows.values() if r["note_id"] == note
            )
            for note in {r["note_id"] for r in rows.values()}
        ),
        "analysis_notes": list(
            dict.fromkeys(v["notes"] for v in by_batch.values() if v.get("notes"))
        ),
        "themes": sorted(
            result,
            key=lambda t: (-t["note_count"], -t["known_user_count"], -t["comment_count"], t["key"]),
        ),
    }

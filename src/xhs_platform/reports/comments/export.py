"""A repeatable-read task-scoped snapshot. Pending/current comment rows are excluded."""

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4
from sqlalchemy import select, text

from xhs_platform.contracts.core import CoreError, canonical, digest
from xhs_platform.db.catalog_schema import notes
from xhs_platform.db.task_schema import tasks
from xhs_platform.mobile.comments.persistence import page_history, rows_from_history, scope_tasks
from xhs_platform.mobile.comments.service import summary
from xhs_platform.reports.datasets.package import sha
from xhs_platform.reports.runs.files import atomic_json, inventory

from .contracts import ResearchRequest

WORKFLOW = {
    "name": "codex-comment-workflow",
    "version": "1",
    "release_sha256": digest("local-comment-workflow-1"),
}


def comment_key(row):
    return row["note_id"] + "/" + row["comment_id"]


def batches(rows):
    # Every primary fragment is bounded; root anchors are context, never extra samples.
    by_id = {comment_key(r): r for r in rows}
    fragments = []
    for row in sorted(
        rows,
        key=lambda r: (
            r["note_id"],
            r["root_comment_id"],
            r["comment_id"] != r["root_comment_id"],
            r["comment_id"],
        ),
    ):
        body = row.get("body_text")
        if not isinstance(body, str) or row.get("body_completeness") != "complete":
            continue
        parts = []
        part = ""
        size = 0
        for char in body:
            n = len(char.encode())
            if size + n > 24000:
                parts.append(part)
                part = ""
                size = 0
            part += char
            size += n
        parts.append(part)
        root = by_id.get(row["note_id"] + "/" + row["root_comment_id"])
        for index, part in enumerate(parts):
            fragments.append(
                {
                    "comment_key": comment_key(row),
                    "note_id": row["note_id"],
                    "root_comment_id": row["root_comment_id"],
                    "parent_comment_id": row.get("parent_comment_id"),
                    "user_id": row.get("user_id"),
                    "likes_count": row.get("likes_count"),
                    "likes_precision": row.get("precision", {}).get("likes_count", "missing"),
                    "text": part,
                    "segment": index,
                    "segments": len(parts),
                    "root_context": (root.get("body_text") or "")[:1000]
                    if root and root is not row
                    else None,
                }
            )
    groups = []
    group = []
    size = 0
    import json

    for f in fragments:
        n = len(json.dumps(f, ensure_ascii=False).encode())
        if group and (size + n > 48000 or len(group) >= 80):
            groups.append(group)
            group = []
            size = 0
        group.append(f)
        size += n
    if group:
        groups.append(group)
    return [{"batch_id": f"batch-{i + 1:04d}", "fragments": g} for i, g in enumerate(groups)]


def prepare(engine, root, request, expected_database):
    request = ResearchRequest.model_validate(request)
    with (
        engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn,
        conn.begin(),
    ):
        conn.execute(text("SET TRANSACTION READ ONLY"))
        database, cutoff = conn.execute(
            text("SELECT current_database(),transaction_timestamp()")
        ).one()
        if database != expected_database:
            raise CoreError("DB_IDENTITY_MISMATCH", "validation")
        task = conn.execute(select(tasks).where(tasks.c.id == request.task_id)).mappings().first()
        if not task or task["task_type"] != "collect_note_comments":
            raise CoreError("COMMENT_SCOPE_INVALID", "validation")
        task_ids = [str(x) for x in scope_tasks(conn, request.task_id)]
        rows = list(rows_from_history(page_history(conn, request.task_id)).values())
        import json

        cover = json.loads(canonical(summary(conn, request.task_id)))
        ids = [r["note_id"] for r in cover["targets"]]
        metadata = [
            dict(r)
            for r in conn.execute(
                select(
                    notes.c.note_id,
                    notes.c.title,
                    notes.c.author_id,
                    notes.c.likes_count,
                    notes.c.current_fields_meta,
                ).where(notes.c.note_id.in_(ids))
            ).mappings()
        ]
        payload = dict(task["request_json"])
    run_id = str(uuid4())
    now = datetime.now(UTC)
    run = Path(root).resolve() / now.date().isoformat() / run_id
    run.mkdir(parents=True, mode=0o700)
    req = {
        "kind": "comment-research",
        "title": request.title,
        "date": now.date().isoformat(),
        "task_id": str(request.task_id),
        "previous_report_id": str(request.previous_report_id)
        if request.previous_report_id
        else None,
        "question": request.question or payload["question"],
        "all_library": False,
        "export": {"task_id": str(request.task_id)},
        "products": [],
    }
    atomic_json(run / "input/comments.json", rows)
    atomic_json(run / "input/coverage.json", cover)
    atomic_json(run / "input/notes.json", metadata)
    atomic_json(run / "input/request.json", payload)
    work = batches(rows)
    for batch in work:
        atomic_json(run / "input/batches" / f"{batch['batch_id']}.json", batch)
    manifest = {
        "schema_version": "comment-research-1",
        "task_id": str(request.task_id),
        "task_chain": task_ids,
        "task_status": task["status"],
        "data_cutoff_at": cutoff.isoformat(),
        "row_count": len(rows),
        "batch_ids": [b["batch_id"] for b in work],
        "packages": [],
        "files": inventory(run / "input"),
        "metadata_basis": "catalog metadata at snapshot; comments only from scoped committed observations",
    }
    atomic_json(run / "input/manifest.json", manifest)
    atomic_json(
        run / "sources.json",
        {"internal": [{"task_id": str(request.task_id), "task_chain": task_ids}], "external": []},
    )
    atomic_json(
        run / "run.json",
        {
            "run_id": run_id,
            "request": req,
            "skill": WORKFLOW,
            "status": "generating",
            "stage": "codex_analysis",
            "created_at": now.isoformat(),
            "input_sha256": sha((run / "input/manifest.json").read_bytes()),
            "completed_products": {},
        },
    )
    (run / "GUIDE.md").write_text(
        """# 评论需求研究\n\n在当前Codex会话逐批读取input/batches；保持全批统一主题key。输出Assignment JSON：batch_id、reviewed评论key列表、themes（key/title/summary/suggestion/evidence[{comment_key,quote}]）、notes。引文必须逐字出自本批text。reviewed包含认真审阅且无需求的评论。根锚点只作上下文，不算新增样本。作者回复不能算外部需求用户；点赞代表共鸣线索，不代表购买。主题和建议是分析判断，不能编造用户身份、预算或成交。\n\n用xhs comment save-analysis保存每批；xhs comment finalize生成并登记报告。未处理批次会保留分析缺口。重分析新prepare并关联previous_report_id，不触碰设备。\n"""
    )
    return run

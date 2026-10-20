"""Thin comment commands; collection always runs through the managed Agent."""

import json
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

import typer

from xhs_platform.core.business_cli import request

app = typer.Typer(help="Collect note comments and inspect evidence-backed research")


def command_errors(function):
    from functools import wraps
    from pydantic import ValidationError
    from sqlalchemy.exc import SQLAlchemyError
    from xhs_platform.contracts.core import CoreError

    @wraps(function)
    def wrapped(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except CoreError as exc:
            typer.echo(json.dumps({"error": exc.json()}, ensure_ascii=False))
            raise typer.Exit(2) from None
        except (ValidationError, ValueError, OSError, TypeError, KeyError):
            typer.echo(json.dumps({"error": {"code": "COMMENT_ANALYSIS_INVALID"}}))
            raise typer.Exit(2) from None
        except SQLAlchemyError:
            typer.echo(json.dumps({"error": {"code": "COMMENT_DATABASE_UNAVAILABLE"}}))
            raise typer.Exit(4) from None

    return wrapped


@app.command("collect")
def collect(
    note_id: str | None = None,
    note_url: str | None = None,
    keyword: str | None = None,
    question: str = "用户在关心什么，有哪些未满足需求？",
    scope: str = "broad",
    top: int = 20,
    candidate_target: int = 100,
    root_limit: int = 50,
    reply_limit: int = 50,
    max_runtime_seconds: int = 3600,
    per_note_seconds: int = 180,
    resume_from_task_id: str | None = None,
    source_task_id: str | None = None,
    idempotency_key: str | None = None,
):
    body = {
        "mode": "keyword" if keyword else "single",
        "question": question,
        "scope": scope,
        "top": top,
        "candidate_target": candidate_target,
        "root_limit": root_limit,
        "reply_limit": reply_limit,
        "max_runtime_seconds": max_runtime_seconds,
        "per_note_seconds": per_note_seconds,
    }
    body.update(
        {
            k: v
            for k, v in {
                "note_id": note_id,
                "note_url": note_url,
                "keyword": keyword,
                "resume_from_task_id": resume_from_task_id,
                "source_task_id": source_task_id,
            }.items()
            if v is not None
        }
    )
    request(
        "POST",
        "/api/v1/comment-collections",
        {"request": body, "idempotency_key": idempotency_key or str(uuid4())},
    )


@app.command("list")
def list_comments(
    note_id: str, task_id: str | None = None, after: str | None = None, limit: int = 50
):
    request(
        "GET",
        "/api/v1/catalog/notes/" + quote(note_id, safe="") + "/comments",
        params={"task_id": task_id, "after": after, "limit": limit},
    )


@app.command("prepare-analysis")
@command_errors
def prepare_analysis(
    task_id: str = typer.Option(...),
    title: str = "笔记评论需求研究",
    previous_report_id: str | None = None,
    root: Path = Path("data/reports"),
):
    from xhs_platform.core.config import load_settings
    from xhs_platform.db.connection import make_engine
    from xhs_platform.reports.comments.export import prepare

    settings = load_settings()
    engine = make_engine(settings)
    try:
        run = prepare(
            engine,
            root,
            {"task_id": task_id, "title": title, "previous_report_id": previous_report_id},
            settings.expected_database,
        )
        typer.echo(
            json.dumps(
                {"run_id": run.name, "path": str(run), "guide": str(run / "GUIDE.md")},
                ensure_ascii=False,
            )
        )
    finally:
        engine.dispose()


@app.command("save-analysis")
@command_errors
def save_analysis(
    run_id: str = typer.Option(...),
    assignment: Path = typer.Option(...),
    root: Path = Path("data/reports"),
):
    from xhs_platform.reports.comments.analysis import save_analysis as save
    from xhs_platform.reports.runs.lifecycle import find_run

    typer.echo(
        json.dumps(
            save(find_run(root, run_id), json.loads(assignment.read_text())), ensure_ascii=False
        )
    )


@app.command("finalize")
@command_errors
def finalize_analysis(run_id: str = typer.Option(...), root: Path = Path("data/reports")):
    from xhs_platform.core.config import load_settings
    from xhs_platform.db.connection import make_engine
    from xhs_platform.reports.comments.report import finalize
    from xhs_platform.reports.registry.service import retry_register
    from xhs_platform.reports.runs.lifecycle import find_run

    finalize(find_run(root, run_id))
    settings = load_settings()
    engine = make_engine(settings)
    try:
        row = retry_register(engine, root, run_id, settings.expected_database)
        typer.echo(
            json.dumps(
                {
                    "run_id": run_id,
                    "path": str(root / row["report_path"]),
                    "report_sha256": row["report_sha256"],
                    "status": "completed",
                },
                ensure_ascii=False,
            )
        )
    finally:
        engine.dispose()

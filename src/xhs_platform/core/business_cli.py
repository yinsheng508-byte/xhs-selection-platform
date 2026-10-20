"""Thin HTTP CLI; no collection/executor logic."""

import json
from pathlib import Path
from uuid import uuid4

import httpx
import typer

from xhs_platform.core.config import load_settings


def request(method, path, body=None, params=None):
    try:
        settings = load_settings()
        with httpx.Client(
            base_url=f"http://127.0.0.1:{settings.api_port}", trust_env=False, timeout=10
        ) as client:
            response = client.request(
                method,
                path,
                json=body,
                params={key: value for key, value in (params or {}).items() if value is not None},
            )
        result = response.json()
        code = (
            0
            if response.status_code < 400
            else 3
            if response.status_code == 409
            else 2
            if response.status_code in (400, 413, 422)
            else 4
        )
    except httpx.HTTPError:
        result = {"error": {"code": "API_UNAVAILABLE", "category": "technical"}}
        code = 4
    except (ValueError, TypeError):
        result = {"error": {"code": "INVALID_CONFIGURATION_OR_RESPONSE", "category": "validation"}}
        code = 2
    typer.echo(json.dumps(result, ensure_ascii=False))
    raise typer.Exit(code)


def output_json(output):
    if output != "json":
        typer.echo(
            json.dumps(
                {"error": {"code": "INVALID_PAYLOAD", "message": "Only json output is supported"}}
            )
        )
        raise typer.Exit(2)


task_app = typer.Typer()
collect_app = typer.Typer()
goods_app = typer.Typer()
shop_app = typer.Typer()
note_app = typer.Typer()
sql_app = typer.Typer()


@task_app.command("get")
def get_task(task_id: str, output: str = "json"):
    output_json(output)
    request("GET", "/api/v1/tasks/" + task_id)


def control_command(action):
    def command(task_id: str, human_cleared: bool = False, output: str = "json"):
        output_json(output)
        request("POST", "/api/v1/tasks/" + task_id + ":" + action, {"human_cleared": human_cleared})

    return command


for action in ("pause", "resume", "cancel", "retry-failed"):
    task_app.command(action)(control_command(action))


def words(keyword, keywords_file):
    values = [keyword] if keyword else []
    if keywords_file:
        try:
            values += [
                line.strip() for line in keywords_file.read_text().splitlines() if line.strip()
            ]
        except OSError:
            typer.echo(
                json.dumps(
                    {"error": {"code": "INVALID_PAYLOAD", "message": "Keyword file unreadable"}}
                )
            )
            raise typer.Exit(2) from None
    return values


@collect_app.command("goods")
def collect_goods(
    keyword: str | None = None,
    keywords_file: Path | None = None,
    target: int = 200,
    sort_type: str = "general",
    idempotency_key: str | None = None,
    output: str = "json",
    detail_policy: str | None = None,
    max_runtime_seconds: int = 3600,
    max_operations: int = 2000,
    max_swipes: int = 1000,
):
    output_json(output)
    request(
        "POST",
        "/api/v1/collection/tasks",
        {
            "task_type": "collect_goods",
            **({"detail_policy": detail_policy} if detail_policy is not None else {}),
            "keywords": words(keyword, keywords_file),
            "target": target,
            "sort_type": sort_type,
            "max_runtime_seconds": max_runtime_seconds,
            "max_operations": max_operations,
            "max_swipes": max_swipes,
            "idempotency_key": idempotency_key or str(uuid4()),
        },
    )


@collect_app.command("notes")
def collect_notes(
    keyword: str = typer.Option(...),
    target: int = 100,
    detail_top: int = 20,
    idempotency_key: str | None = None,
    output: str = "json",
    max_runtime_seconds: int = 3600,
    max_operations: int = 2000,
    max_swipes: int = 1000,
    focus_note_id: list[str] | None = typer.Option(None, "--focus-note-id"),
    keyword_root: list[str] | None = typer.Option(None, "--keyword-root"),
    context_goods_id: str | None = None,
    context_seller_id: str | None = None,
):
    output_json(output)
    request(
        "POST",
        "/api/v1/collection/tasks",
        {
            "task_type": "collect_notes",
            "keywords": [keyword],
            "target": target,
            "detail_top": detail_top,
            "max_runtime_seconds": max_runtime_seconds,
            "max_operations": max_operations,
            "max_swipes": max_swipes,
            "focus_note_ids": focus_note_id or [],
            "keyword_roots": keyword_root or [],
            "context_goods_id": context_goods_id,
            "context_seller_id": context_seller_id,
            "idempotency_key": idempotency_key or str(uuid4()),
        },
    )


@collect_app.command("shop")
def collect_shop(
    seller_id: str = typer.Option(..., "--seller-id"),
    target: int = 100,
    idempotency_key: str | None = None,
    output: str = "json",
    detail_policy: str | None = None,
):
    output_json(output)
    request(
        "POST",
        "/api/v1/collection/tasks",
        {
            "task_type": "collect_shop_goods",
            **({"detail_policy": detail_policy} if detail_policy is not None else {}),
            "seller_id": seller_id,
            "target": target,
            "idempotency_key": idempotency_key or str(uuid4()),
        },
    )


def query_command(kind):
    def query(
        limit: int = 50,
        cursor: str | None = None,
        include_pending: bool = False,
        include_deleted: bool = False,
        text: str | None = None,
        output: str = "json",
    ):
        output_json(output)
        params = {
            "limit": limit,
            "include_pending": include_pending,
            "include_deleted": include_deleted,
        }
        if cursor:
            params["cursor"] = cursor
        if text:
            params["text"] = text
        request("GET", "/api/v1/catalog/" + kind, params=params)

    return query


for app, kind in ((goods_app, "goods"), (shop_app, "shops"), (note_app, "notes")):
    app.command("query")(query_command(kind))


@note_app.command("get")
def get_note(note_id: str, detail_key: str | None = None, output: str = "json"):
    from urllib.parse import quote

    output_json(output)
    params = {"detail_key": detail_key} if detail_key else None
    request("GET", "/api/v1/catalog/notes/" + quote(note_id, safe=""), params=params)


@sql_app.command("audit")
def sql_audit(
    summary: str = typer.Option(..., "--summary"),
    sql_digest: str = typer.Option(..., "--sql-digest"),
    affected_rows: int = typer.Option(..., "--affected-rows"),
    result: str = "success",
    output: str = "json",
):
    output_json(output)
    request(
        "POST",
        "/api/v1/operations/sql-audits",
        {
            "summary": summary,
            "sql_digest": sql_digest,
            "affected_rows": affected_rows,
            "result": result,
        },
    )

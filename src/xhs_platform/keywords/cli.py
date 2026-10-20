import json
from pathlib import Path

import typer

from xhs_platform.core.business_cli import output_json, request
from xhs_platform.core.business_cli import goods_app, shop_app

keyword_app = typer.Typer(help="Generated words enter the collection queue immediately.")
root_app = typer.Typer(help="Lightweight roots; saving does not start collection.")


@keyword_app.command("expand")
def expand(pack_file: Path = typer.Option(...), output: str = "json"):
    output_json(output)
    try:
        body = json.loads(pack_file.read_text())
    except (ValueError, OSError):
        typer.echo(json.dumps({"error": {"code": "INVALID_KEYWORD_PACK"}}))
        raise typer.Exit(2) from None
    request("POST", "/api/v1/keywords:enqueue", body)


@keyword_app.command("query")
def query(after: int = 0, limit: int = 50, output: str = "json"):
    output_json(output)
    request("GET", "/api/v1/keywords", params={"after": after, "limit": limit})


@keyword_app.command("sources")
def sources(keyword_id: int, after: int = 0, limit: int = 50, output: str = "json"):
    output_json(output)
    request(
        "GET", f"/api/v1/keywords/{keyword_id}/sources", params={"after": after, "limit": limit}
    )


@root_app.command("save")
def save_root(file: Path = typer.Option(...), output: str = "json"):
    output_json(output)
    try:
        body = json.loads(file.read_text())
    except (ValueError, OSError):
        typer.echo(json.dumps({"error": {"code": "INVALID_ROOT_INPUT"}}))
        raise typer.Exit(2) from None
    request("POST", "/api/v1/keyword-roots", body)


@root_app.command("query")
def query_roots(after: int = 0, limit: int = 50, output: str = "json"):
    output_json(output)
    request("GET", "/api/v1/keyword-roots", params={"after": after, "limit": limit})


@root_app.command("status")
def root_status(root_id: int, status: str, output: str = "json"):
    output_json(output)
    request("POST", f"/api/v1/keyword-roots/{root_id}:status", params={"status": status})


@root_app.command("combine")
def combine(root_id: int, file: Path = typer.Option(...), output: str = "json"):
    output_json(output)
    try:
        body = json.loads(file.read_text())
    except (ValueError, OSError):
        typer.echo(json.dumps({"error": {"code": "INVALID_ROOT_INPUT"}}))
        raise typer.Exit(2) from None
    request("POST", f"/api/v1/keyword-roots/{root_id}:combine", body)


@shop_app.command("resolve")
def resolve_shop(
    seller_id: str | None = None,
    goods_id: str | None = None,
    link: str | None = None,
    output: str = "json",
):
    output_json(output)
    request(
        "POST",
        "/api/v1/shops:resolve",
        {"seller_id": seller_id, "goods_id": goods_id, "link": link},
    )


@shop_app.command("collection-goods")
def shop_goods(seller_id: str, after: str = "", limit: int = 50, output: str = "json"):
    output_json(output)
    request(
        "GET",
        f"/api/v1/shops/{seller_id}/collection-goods",
        params={"after": after, "limit": limit},
    )


@shop_app.command("sources")
def shop_sources(seller_id: str, after: int = 0, limit: int = 50, output: str = "json"):
    output_json(output)
    request("GET", f"/api/v1/shops/{seller_id}/sources", params={"after": after, "limit": limit})


@shop_app.command("collect")
def collect_shop(
    seller_id: str | None = None,
    goods_id: str | None = None,
    link: str | None = None,
    target: int = 100,
    idempotency_key: str | None = None,
    max_runtime_seconds: int = 3600,
    max_operations: int = 2000,
    max_swipes: int = 1000,
    output: str = "json",
):
    from uuid import uuid4

    output_json(output)
    request(
        "POST",
        "/api/v1/collection/shops:enqueue",
        {
            "idempotency_key": idempotency_key or str(uuid4()),
            "entries": [{"seller_id": seller_id, "goods_id": goods_id, "link": link}],
            "target": target,
            "max_runtime_seconds": max_runtime_seconds,
            "max_operations": max_operations,
            "max_swipes": max_swipes,
        },
    )


@goods_app.command("sources")
def goods_sources(goods_id: str, after: int = 0, limit: int = 50, output: str = "json"):
    output_json(output)
    request("GET", f"/api/v1/goods/{goods_id}/sources", params={"after": after, "limit": limit})

"""Monitoring CLI commands; root registration is owned by integration."""

import typer

from xhs_platform.core.business_cli import output_json, request

monitor_app = typer.Typer(help="Preview, manage, and run monitored goods and shops.")
REQUIRED_LINK = typer.Option(..., "--link")
REQUIRED_DIGEST = typer.Option(..., "--preview-digest")
REQUIRED_KIND = typer.Argument(...)


@monitor_app.command("preview-links")
def preview_links_command(link: list[str] = REQUIRED_LINK, output: str = "json"):
    output_json(output)
    request("POST", "/api/v1/monitoring/preview", {"links": link})


@monitor_app.command("preview-collection")
def preview_collection_command(
    task_id: str | None = None,
    keyword_id: int | None = None,
    minimum_sales: int | None = None,
    limit: int = 500,
    output: str = "json",
):
    output_json(output)
    request(
        "POST",
        "/api/v1/monitoring/preview",
        {
            "task_id": task_id,
            "keyword_id": keyword_id,
            "minimum_sales": minimum_sales,
            "limit": limit,
        },
    )


@monitor_app.command("add-links")
def add_links_command(
    link: list[str] = REQUIRED_LINK,
    preview_digest: str = REQUIRED_DIGEST,
    include_shops: bool = False,
    add_reason: str | None = None,
    output: str = "json",
):
    output_json(output)
    request(
        "POST",
        "/api/v1/monitoring/commit",
        {
            "links": link,
            "preview_digest": preview_digest,
            "include_shops": include_shops,
            "add_reason": add_reason,
        },
    )


@monitor_app.command("add-collection")
def add_collection_command(
    preview_digest: str = REQUIRED_DIGEST,
    task_id: str | None = None,
    keyword_id: int | None = None,
    minimum_sales: int | None = None,
    include_shops: bool = False,
    add_reason: str | None = None,
    limit: int = 500,
    output: str = "json",
):
    output_json(output)
    request(
        "POST",
        "/api/v1/monitoring/commit",
        {
            "task_id": task_id,
            "keyword_id": keyword_id,
            "minimum_sales": minimum_sales,
            "limit": limit,
            "preview_digest": preview_digest,
            "include_shops": include_shops,
            "add_reason": add_reason,
        },
    )


@monitor_app.command("list")
def list_command(
    kind: str = REQUIRED_KIND,
    limit: int = 50,
    after_id: int | None = None,
    status: str | None = None,
    output: str = "json",
):
    output_json(output)
    request(
        "GET",
        "/api/v1/monitoring/targets/" + kind,
        params={"limit": limit, "after_id": after_id, "status": status},
    )


def control_command(action):
    def command(kind: str, platform_id: str, output: str = "json"):
        output_json(output)
        request("POST", f"/api/v1/monitoring/targets/{kind}/{platform_id}:{action}")

    return command


for operation in ("pause", "resume", "remove"):
    monitor_app.command(operation)(control_command(operation))


@monitor_app.command("run-due")
def run_due_command(kind: str = REQUIRED_KIND, output: str = "json"):
    output_json(output)
    request("POST", "/api/v1/monitoring/runs:create-due", params={"kind": kind})


@monitor_app.command("run-manual")
def run_manual_command(
    kind: str = REQUIRED_KIND,
    idempotency_key: str = typer.Option(..., "--idempotency-key"),
    target_id: list[str] | None = None,
    output: str = "json",
):
    output_json(output)
    request(
        "POST",
        "/api/v1/monitoring/runs:create-manual",
        {"kind": kind, "idempotency_key": idempotency_key, "target_ids": target_id},
    )


@monitor_app.command("history")
def history_command(
    kind: str = REQUIRED_KIND,
    platform_id: str = typer.Argument(...),
    limit: int = 50,
    before_id: int | None = None,
    output: str = "json",
):
    output_json(output)
    request(
        "GET",
        f"/api/v1/monitoring/observations/{kind}/{platform_id}",
        params={"limit": limit, "before_id": before_id},
    )


@monitor_app.command("recalculate")
def recalculate_command(kind: str, platform_id: str, output: str = "json"):
    output_json(output)
    request("POST", f"/api/v1/monitoring/metrics/{kind}/{platform_id}:recalculate")


@monitor_app.command("rank")
def rank_command(name: str, limit: int = 50, after: str | None = None, output: str = "json"):
    output_json(output)
    request("GET", f"/api/v1/rankings/{name}", params={"limit": limit, "after": after})


if __name__ == "__main__":
    monitor_app()

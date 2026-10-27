import json
from urllib.parse import urlsplit

import httpx
import typer
from pydantic import ValidationError
from typer.exceptions import TyperException

from xhs_platform import __version__
from xhs_platform.core.business_cli import (
    collect_app,
    goods_app,
    note_app,
    shop_app,
    sql_app,
    task_app,
)
from xhs_platform.core.config import load_settings
from xhs_platform.core.health import HealthReport
from xhs_platform.keywords.cli import keyword_app, root_app
from xhs_platform.mobile.comments.cli import app as comment_app
from xhs_platform.monitoring.cli import monitor_app
from xhs_platform.reports.datasets.cli import app as dataset_app
from xhs_platform.reports.runs.cli import app as report_app
from xhs_platform.mobile.rankings.cli import app as ranking_app

app = typer.Typer(help="XHS selection platform CLI (F01 bootstrap).")


def fetch_health(url: str) -> tuple[dict, int]:
    try:
        parts = urlsplit(url)
        base = httpx.URL(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return {"status": "error", "code": "INVALID_API_URL"}, 1
        endpoint = base.copy_with(path=base.path.rstrip("/") + "/api/v1/health")
    except (httpx.InvalidURL, ValueError):
        return {"status": "error", "code": "INVALID_API_URL"}, 1
    try:
        response = httpx.get(endpoint, timeout=5, trust_env=False)
        report = HealthReport.model_validate(response.json())
        ok = (
            response.status_code == 200 and report.status == "ok" and report.database.status == "ok"
        )
        data = report.model_dump()
        if not ok:
            data.update(
                status="error",
                http_status=response.status_code,
                code="API_HTTP_ERROR" if response.status_code != 200 else "API_UNHEALTHY",
            )
        return data, 0 if ok else 1
    except httpx.HTTPError:
        return {"status": "error", "code": "API_UNAVAILABLE"}, 1
    except (ValidationError, ValueError):
        return {"status": "error", "code": "INVALID_HEALTH_RESPONSE"}, 1


@app.command()
def health(api_url: str | None = None):
    """Read live API and PostgreSQL health; errors exit nonzero."""
    try:
        if api_url is None:
            settings = load_settings()
            api_url = f"http://127.0.0.1:{settings.api_port}"
        data, code = fetch_health(api_url)
    except ValueError:
        data, code = {"status": "error", "code": "INVALID_CONFIGURATION"}, 1
    typer.echo(json.dumps(data))
    raise typer.Exit(code)


@app.command()
def version():
    """Print installed platform version."""
    typer.echo(__version__)


@app.callback()
def root():
    pass


def main():
    try:
        result = app(standalone_mode=False)
    except TyperException:
        typer.echo(
            json.dumps(
                {
                    "error": {
                        "code": "INVALID_PAYLOAD",
                        "category": "validation",
                        "message": "Invalid or missing CLI arguments",
                    }
                }
            )
        )
        raise SystemExit(2) from None
    raise SystemExit(result if isinstance(result, int) else 0)


for command, name in (
    (task_app, "task"),
    (collect_app, "collect"),
    (goods_app, "goods"),
    (shop_app, "shop"),
    (note_app, "note"),
    (sql_app, "sql"),
):
    app.add_typer(command, name=name)


app.add_typer(monitor_app, name="monitor")
app.add_typer(dataset_app, name="dataset")
app.add_typer(report_app, name="report")
app.add_typer(ranking_app, name="ranking")
app.add_typer(keyword_app, name="keyword")
app.add_typer(root_app, name="root")

from xhs_platform.selection.cli import app as selection_app

app.add_typer(selection_app, name="selection")
app.add_typer(comment_app, name="comment")

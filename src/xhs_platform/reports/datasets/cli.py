import json
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from typer.exceptions import TyperException

from xhs_platform.contracts.core import CoreError
from xhs_platform.core.config import load_settings
from xhs_platform.db.connection import make_engine
from xhs_platform.reports.datasets.file_source import read_file
from xhs_platform.reports.datasets.models import ExportRequest
from xhs_platform.reports.datasets.monitor_source import installed_adapter
from xhs_platform.reports.datasets.package import sha, verify_package, write_package
from xhs_platform.reports.datasets.reader import load_catalog

app = typer.Typer(help="A02 datasets. Full monitoring exports require frozen C3.")


def run_export(kind, *, ids_file=None, out=None, **options):
    engine = None
    try:
        if ids_file:
            if ids_file.stat().st_size > 1024 * 1024:
                raise CoreError("EXPORT_LIMIT_EXCEEDED", "validation")
            ids = json.loads(ids_file.read_text())
            if not isinstance(ids, dict) or set(ids) - {"goods_ids", "seller_ids"}:
                raise CoreError("INVALID_PAYLOAD", "validation")
            for key in ("goods_ids", "seller_ids"):
                options[key] = list(options.get(key) or []) + ids.get(key, [])
        request = ExportRequest(dataset_type=kind, **options)
        # Reject unavailable full mode before connecting to any DB or writing a file.
        monitor = installed_adapter() if request.mode == "full" and request.input_file is None and request.stage!='published' else None
        if request.input_file is not None:
            bundle = read_file(request)
        else:
            settings = load_settings()
            engine = make_engine(settings)
            bundle = load_catalog(engine, request, settings.expected_database, Path.cwd() / "data", monitor)
        result = write_package(bundle, request, out or Path("data/datasets"))
        typer.echo(json.dumps(result, ensure_ascii=False))
    except CoreError as exc:
        typer.echo(json.dumps({"status": "error", "error": exc.json()}, ensure_ascii=False))
        raise typer.Exit(1) from None
    except (ValidationError, ValueError, TypeError, OSError):
        typer.echo(json.dumps({"status": "error", "error": {"code": "INVALID_PAYLOAD",
                         "message": "Check arguments, input files and output directory"}}))
        raise typer.Exit(2) from None
    except SQLAlchemyError:
        typer.echo(json.dumps({"status": "error", "error": {"code": "DB_QUERY_FAILED"}}))
        raise typer.Exit(1) from None
    finally:
        if engine is not None:
            engine.dispose()


def register(kind):
    # Three commands share exactly the same scope, limit and serialization options.
    def export(
        direction: str | None = None, keyword: str | None = None,
        input_file: Path | None = None, sheet: str | None = None, batch_id: str | None = None,
        title_contains: str | None = None, task_id: str | None = None,
        goods_id: Annotated[list[str] | None, typer.Option()] = None,
        seller_id: Annotated[list[str] | None, typer.Option()] = None, ids_file: Path | None = None,
        sales_min: str | None = None, price_max: str | None = None,
        discovered_from: str | None = None, discovered_to: str | None = None,
        history_from: str | None = None, history_to: str | None = None,
        history_days: int = 30, as_of: str | None = None, limit: int = 1000,
        related_limit: int = 20000, max_bytes: int = 100 * 1024 * 1024,
        allow_partial: bool = False, mode: str = "full", format: str = "json",
        stage: str = 'candidate', dataset_id: str | None = None,
        out: Path | None = None, output: str = "json",
    ):
        if output != "json":
            typer.echo(json.dumps({"error": {"code": "INVALID_OUTPUT_FORMAT"}}))
            raise typer.Exit(2)
        run_export(kind, direction=direction, keyword=keyword, title_contains=title_contains,
            input_file=input_file, sheet=sheet, batch_id=batch_id,
            task_id=task_id, goods_ids=goods_id or [], seller_ids=seller_id or [], ids_file=ids_file,
            sales_min=sales_min, price_max=price_max, discovered_from=discovered_from,
            discovered_to=discovered_to, history_from=history_from, history_to=history_to,
            history_days=history_days, as_of=as_of, limit=limit, related_limit=related_limit,
            max_bytes=max_bytes, allow_partial=allow_partial, mode=mode, format=format, out=out,
            stage=stage,dataset_id=dataset_id)
    app.command(name=kind)(export)


for kind in ("research-context", "survey-candidates", "product-analysis"):
    register(kind)


@app.command("verify")
def verify(path: Path):
    try:
        typer.echo(json.dumps(verify_package(path)))
    except CoreError as exc:
        typer.echo(json.dumps({"error": exc.json()}))
        raise typer.Exit(1) from None


def main():
    try:
        result = app(standalone_mode=False)
    except TyperException:
        typer.echo(json.dumps({"error": {"code": "INVALID_PAYLOAD"}}))
        raise SystemExit(2) from None
    raise SystemExit(result if isinstance(result, int) else 0)


@app.command("replay")
def replay(params: Path, out: Path | None = None):
    """Re-export a user file with recorded filters, refusing changed source bytes."""
    try:
        if params.stat().st_size > 1024 * 1024:
            raise CoreError("EXPORT_LIMIT_EXCEEDED", "validation")
        saved = json.loads(params.read_text())
        request = ExportRequest.model_validate(saved["request"])
        if not request.input_file or sha(request.input_file.read_bytes()) != saved["sha256"]:
            raise CoreError("SOURCE_FILE_CHANGED", "conflict")
    except CoreError as exc:
        typer.echo(json.dumps({"error": exc.json()}))
        raise typer.Exit(1) from None
    except (ValueError, KeyError, OSError):
        typer.echo(json.dumps({"error": {"code": "INVALID_PAYLOAD"}}))
        raise typer.Exit(2) from None
    run_export(request.dataset_type, out=out, **request.model_dump(exclude={"dataset_type"}))

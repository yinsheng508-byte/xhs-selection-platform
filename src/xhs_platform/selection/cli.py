import json
from pathlib import Path

import typer
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from xhs_platform.contracts.core import CoreError
from xhs_platform.selection.service import Request, Service

REQUEST_OPTION = typer.Option(...)

app = typer.Typer(help="选品快捷操作：复用既有调度、数据和Skill。")


@app.command("run")
def run(request: Path = REQUEST_OPTION, state_root: Path | None = None):
    try:
        if request.stat().st_size > 1024 * 1024:
            raise ValueError("Request too large")
        value = Service(state_root=state_root).run(Request.model_validate_json(request.read_text()))
        typer.echo(json.dumps(value, ensure_ascii=False, default=str))
    except CoreError as exc:
        typer.echo(json.dumps({"status": "error", "error": exc.json()}, ensure_ascii=False))
        raise typer.Exit(2) from None
    except SQLAlchemyError:
        typer.echo(
            json.dumps({"status": "error", "error": {"code": "SELECTION_DATABASE_UNAVAILABLE"}})
        )
        raise typer.Exit(2) from None
    except (ValidationError, ValueError, OSError, TypeError):
        typer.echo(json.dumps({"status": "error", "error": {"code": "INVALID_SELECTION_REQUEST"}}))
        raise typer.Exit(2) from None

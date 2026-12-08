"""Local commands; does not load Settings, call the business API or write PG."""

import json
import os
import subprocess
from pathlib import Path
from typing import Annotated

import typer

from .models import RankingError, counts
from .recovery import prepare_resume, record_failure
from .report import export
from .runner import Runner
from .store import RunLock, Store

app = typer.Typer(help="千帆账号榜→低粉账号→店铺销量前三（被动抓包）")
DEFAULT_ROOT = Path.home() / ".xhs-selection-platform/ranking-runs"
WINDOWS_RUNTIME_KEYS = (
    "XHS_RANK_LDPLAYER_DIR", "XHS_RANK_LDPLAYER_INDEX",
    "XHS_RANK_CAPTURE_PYTHON", "XHS_RANK_CONFDIR",
)


def runtime_config():
    if os.name != "nt":
        return {}
    values = {key: os.environ.get(key, "") for key in WINDOWS_RUNTIME_KEYS}
    values["XHS_RANK_LDPLAYER_INDEX"] = values["XHS_RANK_LDPLAYER_INDEX"] or "0"
    if (
        not values["XHS_RANK_LDPLAYER_INDEX"].isdecimal()
        or not Path(values["XHS_RANK_LDPLAYER_DIR"]).is_dir()
        or not Path(values["XHS_RANK_CAPTURE_PYTHON"]).is_file()
        or not (Path(values["XHS_RANK_CONFDIR"]) / "mitmproxy-ca-cert.pem").is_file()
    ):
        raise RankingError("WINDOWS_RANKING_CONFIGURATION_REQUIRED", human=True)
    return {key: str(Path(value).resolve()) if key != "XHS_RANK_LDPLAYER_INDEX" else value
            for key, value in values.items()}


@app.callback()
def root(
    ctx: typer.Context,
    root: Annotated[Path, typer.Option()] = DEFAULT_ROOT,
):
    ctx.obj = root.resolve()


def emit(run, paths=None):
    result = {
        "run_id": run["run_id"],
        "run_state": run["run_state"],
        "stage": run["stage"],
        "outcome": run.get("outcome"),
        "counts": counts(run),
        "next_action": run.get("next_action"),
        "cleanup_status": run.get("cleanup"),
        "report_paths": paths or (run["exports"][-1]["paths"] if run["exports"] else {}),
        "incident": run["incidents"][-1] if run["incidents"] else None,
    }
    typer.echo(json.dumps(result, ensure_ascii=False))
    code = {"needs_agent": 20, "needs_human": 21, "stopped": 130}.get(
        run["run_state"], 0 if run.get("outcome") in {"completed", "completed_with_limits"} else 3
    )
    raise typer.Exit(code)


def fail(error):
    typer.echo(
        json.dumps(
            {
                "error": error.code,
                "details": error.details,
                "next_action": "human" if error.human else "inspect",
            },
            ensure_ascii=False,
        )
    )
    raise typer.Exit(21 if error.human else 20 if "ESCALATION" in error.code else 2)


def open_store(root, run_id):
    if not (root / run_id / "state.sqlite").is_file():
        raise RankingError("RUN_NOT_FOUND")
    return Store(root, run_id)


def execute(store):
    run = store.load()
    repo = Path(__file__).resolve().parents[4]
    sha = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    if not run["implementation_history"] or run["implementation_history"][-1] != sha:
        run["implementation_history"].append(sha)
    store.save(run)
    previous = {}
    try:
        for key, value in run.get("runtime_config", {}).items():
            if key in WINDOWS_RUNTIME_KEYS:
                previous[key] = os.environ.get(key)
                os.environ[key] = value
        Runner(store).execute()
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    try:
        paths = export(store)
    except Exception as error:  # noqa: BLE001 -- export boundary retains facts and emits a repair receipt
        run = store.load()
        run["stage"] = "report"
        record_failure(run, RankingError("EXPORT_FAILED", details={"type": type(error).__name__}))
        run["outcome"] = "partial" if counts(run)["R"] else "failed"
        store.save(run)
        paths = None
    return store.load(), paths


@app.command()
def collect(
    ctx: typer.Context,
    device: str = "emulator-1",
    limit: int = 200,
    fans_lt: int = 2000,
    top_k: int = 3,
):
    os.umask(0o077)
    if (device, limit, fans_lt, top_k) != ("emulator-1", 200, 2000, 3):
        fail(RankingError("UNSUPPORTED_SCOPE"))
    lock, store = None, None
    try:
        lock = RunLock(ctx.obj)
        active = Store.active(ctx.obj)
        if active:
            result, paths = active, None
        else:
            runtime = runtime_config()
            store = Store.create(ctx.obj)
            if runtime:
                run = store.load()
                run["runtime_config"] = runtime
                store.save(run)
            result, paths = execute(store)
    except RankingError as error:
        fail(error)
    finally:
        if store:
            store.close()
        if lock:
            lock.close()
    emit(result, paths)


@app.command()
def resume(ctx: typer.Context, run_id: str = typer.Option(...), repair_note: str | None = None):
    os.umask(0o077)
    lock, store = None, None
    try:
        lock = RunLock(ctx.obj)
        store = open_store(ctx.obj, run_id)
        run = store.load()
        if run["run_state"] == "finished":
            result, paths = run, None
        else:
            prepare_resume(run, repair_note)
            (store.directory / "stop").unlink(missing_ok=True)
            store.save(run)
            if run["stage"] == "report" and run["cleanup"].get("restored"):
                # Export recovery must never reacquire a device or recollect.
                from .models import outcome

                run.update(run_state="finished", outcome=outcome(run))
                store.save(run)
                paths, result = export(store), store.load()
            else:
                result, paths = execute(store)
    except RankingError as error:
        fail(error)
    finally:
        if store:
            store.close()
        if lock:
            lock.close()
    emit(result, paths)


@app.command()
def status(ctx: typer.Context, run_id: str = typer.Option(...)):
    try:
        store = open_store(ctx.obj, run_id)
        run = store.load()
        store.close()
    except RankingError as error:
        fail(error)
    typer.echo(
        json.dumps(
            {
                "run_id": run_id,
                "run_state": run["run_state"],
                "stage": run["stage"],
                "outcome": run.get("outcome"),
                "counts": counts(run),
                "next_action": run.get("next_action"),
                "cleanup": run["cleanup"],
                "incident": run["incidents"][-1] if run["incidents"] else None,
            },
            ensure_ascii=False,
        )
    )


@app.command()
def stop(ctx: typer.Context, run_id: str = typer.Option(...)):
    try:
        store = open_store(ctx.obj, run_id)
        run = store.load()
        if run["run_state"] == "running":
            (store.directory / "stop").touch(mode=0o600)
        store.close()
    except RankingError as error:
        fail(error)
    typer.echo(json.dumps({"run_id": run_id, "stop_requested": run["run_state"] == "running"}))


@app.command()
def report(ctx: typer.Context, run_id: str = typer.Option(...)):
    store, lock = None, None
    try:
        lock = RunLock(ctx.obj)
        store = open_store(ctx.obj, run_id)
        paths = export(store)
        typer.echo(json.dumps({"run_id": run_id, "report_paths": paths}, ensure_ascii=False))
    except RankingError as error:
        fail(error)
    finally:
        if store:
            store.close()
        if lock:
            lock.close()

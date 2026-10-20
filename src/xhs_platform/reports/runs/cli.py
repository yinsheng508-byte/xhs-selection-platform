from pathlib import Path

import typer
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from typer.exceptions import TyperException

from xhs_platform.contracts.core import CoreError
from xhs_platform.core.config import load_settings
from xhs_platform.db.connection import make_engine
from xhs_platform.reports.datasets.monitor_source import installed_adapter
from xhs_platform.reports.datasets.package import json_bytes, serializable
from xhs_platform.reports.registry.service import retry_register
from xhs_platform.reports.runs.contracts import ROOT, RunRequest
from xhs_platform.reports.runs.files import read_json
from xhs_platform.reports.runs.guide import write_guide
from xhs_platform.reports.runs.lifecycle import finalize as publish
from xhs_platform.reports.runs.lifecycle import find_run, record_failure, verify_report_files
from xhs_platform.reports.runs.snapshot import prepare as snapshot
from xhs_platform.reports.runs.snapshot import verify_input

app = typer.Typer(help='Freeze Skill inputs, save and register reports; no AI engine.')


def output(value):
    typer.echo(json_bytes(serializable(value)).decode().strip())


def execute(run, stage, operation):
    try:
        return operation()
    except Exception as exc:
        state = read_json(run / 'run.json')
        if state['status'] not in ('completed', 'register_pending'):
            record_failure(run, stage, exc.error.code if isinstance(exc, CoreError) else 'REPORT_STEP_FAILED')
        raise


@app.command('prepare')
def prepare(request: Path = typer.Option(...), root: Path = ROOT / 'data/reports'):
    req = RunRequest.model_validate(read_json(request))
    engine = None
    try:
        settings = None
        adapter = None
        if not req.packages and not req.export.get('input_file'):
            settings = load_settings()
            engine = make_engine(settings)
            adapter = installed_adapter()
        run = snapshot(req, root, engine=engine, monitor=adapter,
                       expected_database=settings.expected_database if settings else None)
        output({'run_id': run.name, 'path': str(run), 'status': 'generating',
                'input': str(run / 'input/manifest.json')})
    finally:
        if engine:
            engine.dispose()


@app.command('status')
def status(run_id: str = typer.Option(...), root: Path = ROOT / 'data/reports'):
    run = find_run(root, run_id)
    state = read_json(run / 'run.json')
    if (run / 'input').exists():
        verify_input(run, require_current_skill=state['status'] not in ('completed', 'register_pending'))
    if state['status'] in ('completed', 'register_pending'):
        verify_report_files(run)
    output(state)


@app.command('guide')
def guide(run_id: str = typer.Option(...), root: Path = ROOT / 'data/reports'):
    output({'status': 'ok', 'path': str(write_guide(find_run(root, run_id)))})


@app.command('survey')
def survey(run_id: str = typer.Option(...), root: Path = ROOT / 'data/reports'):
    from xhs_platform.reports.runs.scoring import survey as generate
    run = find_run(root, run_id)
    draft, result = execute(run, 'survey', lambda: generate(run))
    output({'status': 'generated', 'run_id': run_id, 'draft': str(draft), 'stats': result['stats']})


@app.command('select-candidates')
def select_candidate_file(candidate: Path = typer.Option(...), request_out: Path = typer.Option(...)):
    from xhs_platform.reports.runs.analysis import selection_from_candidate
    from xhs_platform.reports.runs.files import atomic_json
    req = RunRequest(kind='analysis', title=candidate.stem,
                     products=selection_from_candidate(candidate), candidate_file=candidate)
    atomic_json(request_out, req.model_dump(mode='json'))
    output({'status': 'ok', 'path': str(request_out), 'products': len(req.products)})


@app.command('save-product')
def save_analysis_product(run_id: str = typer.Option(...), key: str = typer.Option(...),
                         draft: Path = typer.Option(...), sources: Path = typer.Option(...),
                         decision: Path = typer.Option(...), root: Path = ROOT / 'data/reports'):
    from xhs_platform.reports.runs.analysis import save_product
    run = find_run(root, run_id)
    output(execute(run, 'analysis', lambda: save_product(run, key, draft, read_json(sources), read_json(decision))))


@app.command('resume')
def resume_analysis(run_id: str = typer.Option(...), root: Path = ROOT / 'data/reports'):
    from xhs_platform.reports.runs.analysis import resume
    output(resume(find_run(root, run_id)))


@app.command('merge')
def merge_analysis(run_id: str = typer.Option(...), root: Path = ROOT / 'data/reports'):
    from xhs_platform.reports.runs.analysis import merge
    run = find_run(root, run_id)
    output({'status': 'generated', 'path': str(execute(run, 'merge', lambda: merge(run)))})


def register_result(run_id, root):
    settings = load_settings()
    engine = make_engine(settings)
    try:
        row = retry_register(engine, root, run_id, settings.expected_database)
        output({'status': 'completed', 'run_id': row['report_id'],
                'path': str(root / row['report_path']), 'report_sha256': row['report_sha256']})
    finally:
        engine.dispose()


@app.command('finalize')
def finalize(run_id: str = typer.Option(...), report: Path = typer.Option(...), sources: Path | None = None,
             root: Path = ROOT / 'data/reports'):
    run = find_run(root, run_id)
    execute(run, 'finalize', lambda: publish(run, report, read_json(sources) if sources else None))
    register_result(run_id, root)


@app.command('retry-register')
def retry_registration(run_id: str = typer.Option(...), root: Path = ROOT / 'data/reports'):
    register_result(run_id, root)


@app.command('fail')
def fail(run_id: str = typer.Option(...), stage: str = typer.Option(...), code: str = typer.Option(...), root: Path = ROOT / 'data/reports'):
    run = find_run(root, run_id)
    record_failure(run, stage, code)
    output({'status': 'recorded', 'run_id': run_id})


@app.command('verify')
def verify(run_id: str = typer.Option(...), root: Path = ROOT / 'data/reports'):
    output(verify_report_files(find_run(root, run_id)))


def main():
    try:
        app(standalone_mode=False)
    except CoreError as exc:
        output({'status': 'error', 'error': exc.json()})
        raise SystemExit(1) from None
    except (ValidationError, ValueError, OSError, KeyError, TypeError, TyperException):
        output({'status': 'error', 'error': {'code': 'INVALID_PAYLOAD'}})
        raise SystemExit(2) from None
    except SQLAlchemyError:
        output({'status': 'error', 'error': {'code': 'REPORT_REGISTER_OR_QUERY_FAILED',
                'suggested_action': 'Read run status; published files remain register_pending'}})
        raise SystemExit(1) from None

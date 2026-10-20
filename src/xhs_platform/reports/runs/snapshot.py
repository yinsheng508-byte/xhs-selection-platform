import shutil
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text

from xhs_platform.contracts.core import CoreError
from xhs_platform.db.catalog_schema import goods
from xhs_platform.reports.datasets.file_source import read_file
from xhs_platform.reports.datasets.models import ExportRequest
from xhs_platform.reports.datasets.package import json_bytes, sha, verify_package, write_package
from xhs_platform.reports.datasets.reader import read_catalog
from xhs_platform.reports.runs.contracts import KINDS, RunRequest, skill_identity
from xhs_platform.reports.runs.files import atomic_json, inventory, read_json, verify_inventory


def prepare(request: RunRequest, root: Path, *, engine=None, expected_database=None,
            monitor=None, max_bytes=1024**3, max_seconds=300):
    started = time.monotonic()
    now = datetime.now(UTC)
    run_id = str(uuid4())
    run = Path(root).resolve() / now.astimezone(ZoneInfo('Asia/Shanghai')).date().isoformat() / run_id
    run.mkdir(parents=True)
    state = {"run_id": run_id, "status": "input_pending", "stage": "snapshot", "attempt": 1,
             "created_at": now.isoformat(), "request": request.model_dump(mode='json'),
             "skill": skill_identity(), "completed_products": {}}
    atomic_json(run / 'run.json', state)
    pending = run / '.input-pending'
    pending.mkdir()
    atomic_json(pending / 'request.json', request.model_dump(mode='json'))
    packages = []
    unique_ids = set()
    cutoff = None

    def add(path):
        nonlocal cutoff
        verify_package(path)
        m = read_json(Path(path) / 'manifest.json')
        if m['dataset_type'] != KINDS[request.kind] or m['truncated']:
            raise CoreError('REPORT_SCOPE_INCOMPLETE', 'validation')
        if packages and cutoff != m['data_cutoff_at']:
            raise CoreError('REPORT_MIXED_SNAPSHOT', 'validation')
        cutoff = m['data_cutoff_at']
        destination = pending / 'datasets' / m['export_id']
        shutil.copytree(path, destination)
        verify_package(destination)
        data = read_json(destination / 'dataset.json')
        unique_ids.update(r['goods_id'] for r in data['goods'])
        packages.append({"path": destination.relative_to(pending).as_posix(),
                         "manifest_sha256": sha((destination / 'manifest.json').read_bytes()),
                         "row_count": m['row_count'], "complete": m['complete'],
                         "data_origin": m['data_origin'], "versions": m['versions'],
                         "coverage_gaps": m['coverage_gaps']})
        if sum(p.stat().st_size for p in pending.rglob('*') if p.is_file()) > max_bytes:
            raise CoreError('REPORT_SNAPSHOT_LIMIT', 'validation')
        if time.monotonic() - started > max_seconds:
            raise CoreError('REPORT_SNAPSHOT_LIMIT', 'validation')

    try:
        expected_count = None
        if request.packages:
            for path in request.packages:
                add(path)
        elif request.export.get('input_file'):
            export = request.export_request()
            add(Path(write_package(read_file(export), export, run / '.exports')['path']))
        else:
            if engine is None:
                raise CoreError('DEPENDENCY_NOT_READY', 'conflict')
            with engine.connect().execution_options(isolation_level='REPEATABLE READ') as conn, conn.begin():
                conn.execute(text('SET TRANSACTION READ ONLY'))
                database, db_cutoff = conn.execute(text(
                    'SELECT current_database(), transaction_timestamp()')).one()
                if database != expected_database:
                    raise CoreError('DB_IDENTITY_MISMATCH', 'validation')
                if request.all_library:
                    expected_count = conn.scalar(select(func.count()).select_from(goods).where(
                        goods.c.deleted_at.is_(None)))
                    if expected_count == 0:
                        state['row_count'] = 0
                        raise CoreError('REPORT_EMPTY_SURVEY', 'business')
                    cursor = None
                    while True:
                        query = select(goods.c.goods_id).where(goods.c.deleted_at.is_(None))
                        if cursor is not None:
                            query = query.where(goods.c.goods_id > cursor)
                        ids = list(conn.scalars(query.order_by(goods.c.goods_id).limit(1000)))
                        if not ids:
                            break
                        export = ExportRequest(dataset_type=KINDS[request.kind], goods_ids=ids)
                        add(Path(write_package(read_catalog(conn, export, db_cutoff,
                            monitor=monitor), export, run / '.exports')['path']))
                        cursor = ids[-1]
                else:
                    exports = [request.export_request()]
                    if request.kind == 'analysis' and len(request.products) > 1 and not request.export:
                        exports = [request.export_request(goods_ids=[p.goods_id]) if p.goods_id else
                                   request.export_request(title_contains=p.keyword, goods_ids=[])
                                   for p in request.products]
                    for export in exports:
                        add(Path(write_package(read_catalog(conn, export, db_cutoff,
                            monitor=monitor), export, run / '.exports')['path']))
        if expected_count is not None and expected_count != len(unique_ids):
            raise CoreError('REPORT_SCOPE_INCOMPLETE', 'validation')
        missing_products = [p.goods_id for p in request.products if p.goods_id and p.goods_id not in unique_ids]
        if missing_products:
            state['unmatched_goods_ids'] = missing_products
            raise CoreError('REPORT_PRODUCT_NOT_FOUND', 'business',
                            message='Explicit selected goods IDs were not returned; inspect run unmatched_goods_ids')
        if request.candidate_file:
            shutil.copyfile(request.candidate_file, pending / 'candidate.md')
        manifest = {"schema_version": "1.0", "data_cutoff_at": cutoff,
                    "all_library": request.all_library, "row_count": len(unique_ids),
                    "expected_row_count": expected_count, "packages": packages,
                    "skill": state['skill'], "files": inventory(pending)}
        atomic_json(pending / 'manifest.json', manifest)
        pending.rename(run / 'input')
        state.update(status='generating', stage='skill', input_sha256=sha(json_bytes(manifest)))
        atomic_json(run / 'run.json', state)
        atomic_json(run / 'sources.json', {"internal": packages, "external": []})
        return run
    except Exception as exc:
        state.update(status='failed', stage='snapshot', error_code=(
            exc.error.code if isinstance(exc, CoreError) else 'SNAPSHOT_FAILED'))
        atomic_json(run / 'run.json', state)
        raise
    finally:
        shutil.rmtree(run / '.exports', ignore_errors=True)


def verify_input(run, *, require_current_skill=True):
    run = Path(run)
    state = read_json(run / 'run.json')
    manifest = read_json(run / 'input/manifest.json')
    if sha((run / 'input/manifest.json').read_bytes()) != state['input_sha256']:
        raise CoreError('REPORT_INPUT_CHANGED', 'validation')
    verify_inventory(run / 'input', manifest['files'])
    if state['request']['kind'] == 'comment-research':
        from xhs_platform.reports.comments.export import WORKFLOW
        if state['skill'] != WORKFLOW:
            raise CoreError('COMMENT_WORKFLOW_INVALID', 'validation')
        return manifest
    if require_current_skill and skill_identity() != state['skill']:
        raise CoreError('SKILL_VERSION_DRIFT', 'validation')
    for entry in manifest['packages']:
        verify_package(run / 'input' / entry['path'])
    return manifest

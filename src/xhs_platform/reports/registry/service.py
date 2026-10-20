from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert

from xhs_platform.catalog.store import audit
from xhs_platform.contracts.core import CoreError
from xhs_platform.reports.registry.schema import analysis_reports
from xhs_platform.reports.runs.files import atomic_json, read_json, safe_path
from xhs_platform.reports.runs.lifecycle import find_run, run_lock, verify_report_files


def metadata(run, root):
    verify_report_files(run)
    state = read_json(Path(run) / 'run.json')
    manifest = read_json(Path(run) / 'input/manifest.json')
    req = state['request']
    rel = Path(run).resolve().relative_to(Path(root).resolve())
    return {'report_id': state['run_id'], 'report_type': req['kind'], 'title': req['title'],
            'input_summary': {'row_count': manifest['row_count'], 'all_library': req['all_library'],
                'filters': {k: v for k, v in req['export'].items() if k != 'input_file'},
                'products': req['products'], 'packages': manifest['packages']},
            'data_cutoff_at': datetime.fromisoformat(manifest['data_cutoff_at']) if manifest['data_cutoff_at'] else None,
            'report_path': (rel / state['report_path']).as_posix(),
            'report_sha256': state['report_sha256'],
            'input_manifest_path': (rel / 'input/manifest.json').as_posix(),
            'input_sha256': state['input_sha256'], 'sources_path': (rel / 'sources.json').as_posix(),
            'sources_sha256': state['sources_sha256'], 'skill_name': state['skill']['name'],
            'skill_version': state['skill']['version'], 'release_sha256': state['skill']['release_sha256'],
            'report_version': 1, 'generated_at': datetime.fromisoformat(state['generated_at']),
            'registered_at': datetime.now(UTC), 'previous_report_id': req['previous_report_id']}


def register(conn, value):
    value = dict(value)
    if value['previous_report_id']:
        previous = conn.execute(select(analysis_reports).where(
            analysis_reports.c.report_id == value['previous_report_id'])).mappings().first()
        if previous is None or previous['report_type'] != value['report_type']:
            raise CoreError('REPORT_PREVIOUS_INVALID', 'validation')
        value['report_version'] = previous['report_version'] + 1
    inserted = conn.scalar(insert(analysis_reports).values(value).on_conflict_do_nothing(
        index_elements=['report_id']).returning(analysis_reports.c.report_id))
    row = dict(conn.execute(select(analysis_reports).where(
        analysis_reports.c.report_id == value['report_id'])).mappings().one())
    for field in value.keys() - {'registered_at'}:
        if row[field] != value[field]:
            raise CoreError('REPORT_REGISTRATION_CONFLICT', 'conflict')
    if inserted:
        audit(conn, 'report_register', 'Register completed Skill report metadata', 1,
              target_type='report', target_ref=value['report_id'])
    return row


def retry_register(engine, root, run_id, expected_database):
    run = find_run(root, run_id)
    with run_lock(run):
        value = metadata(run, root)
        try:
            with engine.begin() as conn:
                if conn.scalar(text('SELECT current_database()')) != expected_database:
                    raise CoreError('DB_IDENTITY_MISMATCH', 'validation')
                row = register(conn, value)
            state = read_json(run / 'run.json')
            state.update(status='completed', stage='completed')
            state.pop('error_code', None)
            atomic_json(run / 'run.json', state)
            return row
        except Exception as exc:
            state = read_json(run / 'run.json')
            state.update(status='register_pending', stage='register', error_code=(
                exc.error.code if isinstance(exc, CoreError) else 'REPORT_REGISTER_FAILED'))
            atomic_json(run / 'run.json', state)
            raise


def read_report(conn, report_id, root):
    row = conn.execute(select(analysis_reports).where(
        analysis_reports.c.report_id == report_id)).mappings().first()
    if row is None:
        raise CoreError('REPORT_NOT_FOUND', 'business')
    row = dict(row)
    run = find_run(root, report_id)
    verify_report_files(run)
    actual = metadata(run, root)
    for field in ('report_path', 'report_sha256', 'input_sha256', 'sources_sha256'):
        if actual[field] != row[field]:
            raise CoreError('REPORT_REGISTRATION_CONFLICT', 'conflict')
    return row, safe_path(root, row['report_path'])

from xhs_platform.core import filelock as fcntl
import os
import re
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4
from urllib.parse import urlsplit

from xhs_platform.contracts.core import CoreError
from xhs_platform.reports.datasets.package import json_bytes, sha
from xhs_platform.reports.runs.contracts import validate_report
from xhs_platform.reports.runs.files import atomic_json, read_json, safe_path
from xhs_platform.reports.runs.snapshot import verify_input


def find_run(root, run_id):
    value = str(UUID(str(run_id)))
    matches = list(Path(root).resolve().glob('????-??-??/' + value))
    if len(matches) != 1:
        raise CoreError('REPORT_NOT_FOUND', 'business')
    return safe_path(root, matches[0].relative_to(Path(root).resolve()))


@contextmanager
def run_lock(run):
    with (Path(run) / '.lock').open('a') as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(file, fcntl.LOCK_UN)


def finalize(run, draft, sources=None):
    run = Path(run)
    if read_json(run / 'run.json')['request']['kind'] == 'comment-research':
        from xhs_platform.reports.comments.report import finalize as comment_finalize
        return comment_finalize(run, draft, sources)
    with run_lock(run):
        state = read_json(run / 'run.json')
        manifest = verify_input(run, require_current_skill=state['status'] not in ('register_pending', 'completed'))
        if state['status'] in ('register_pending', 'completed'):
            if sha(Path(draft).read_bytes()) != state['report_sha256']:
                raise CoreError('REPORT_ALREADY_PUBLISHED', 'conflict')
            return verify_report_files(run)
        request = state['request']
        text = Path(draft).read_text()
        validate_report(text, request['kind'], len(request['products']) or 1)
        if request['kind'] == 'survey' and manifest['row_count'] == 0:
            raise CoreError('REPORT_EMPTY_SURVEY', 'business')
        source_data = dict(sources if sources is not None else read_json(run / 'sources.json'))
        source_data['internal'] = manifest['packages']
        if request['kind'] in ('research', 'analysis') and not source_data.get('external'):
            raise CoreError('REPORT_EXTERNAL_SOURCES_REQUIRED', 'validation')
        for source in source_data.get('external', []):
            if not all(source.get(k) for k in ('url', 'title', 'accessed_at', 'supports')):
                raise CoreError('REPORT_SOURCE_INVALID', 'validation')
            url = urlsplit(source['url'])
            accessed = datetime.fromisoformat(source['accessed_at'])
            if url.scheme not in ('https', 'http') or not url.hostname or url.username or url.password or accessed.tzinfo is None:
                raise CoreError('REPORT_SOURCE_INVALID', 'validation')
        if request['kind'] == 'analysis' and len(request['products']) > 1:
            from xhs_platform.reports.runs.analysis import verify_products
            if {p['key'] for p in request['products']} != set(state['completed_products']):
                raise CoreError('REPORT_ANALYSIS_INCOMPLETE', 'conflict')
            verify_products(run, state)
        atomic_json(run / 'sources.json', source_data)
        prefix = {'research': '选品研究', 'survey': '选品候选清单', 'analysis': '选品分析'}[request['kind']]
        filename_title = request['title']
        if request['kind'] == 'analysis' and request.get('candidate_file'):
            prefix = '选品深度分析'
            filename_title = Path(request['candidate_file']).stem
        title = re.sub(r'[\\/:\x00-\x1f]', '_', filename_title).encode()[:160].decode(errors='ignore')
        name = f"{prefix}_{title}_{request['date']}.md"
        temporary = run / ('.draft-' + uuid4().hex)
        try:
            temporary.write_text(text)
            os.link(temporary, run / name)  # Exclusive, immutable publication; never replaces.
        finally:
            temporary.unlink(missing_ok=True)
        state.update(status='register_pending', stage='register', report_path=name,
                     report_sha256=sha(text.encode()), generated_at=datetime.now(UTC).isoformat(),
                     sources_sha256=sha(json_bytes(source_data)), artifacts=artifact_hashes(run))
        state.pop('error_code', None)
        atomic_json(run / 'run.json', state)
        return verify_report_files(run)


def verify_report_files(run):
    try:
        return _verify_report_files(run)
    except OSError:
        raise CoreError('REPORT_FILE_UNAVAILABLE', 'technical',
                        message='Restore missing or unreadable saved report/input assets') from None


def _verify_report_files(run):
    run = Path(run)
    manifest = verify_input(run, require_current_skill=False)
    state = read_json(run / 'run.json')
    path = safe_path(run, state['report_path'])
    if sha(path.read_bytes()) != state['report_sha256']:
        raise CoreError('REPORT_CONTENT_CHANGED', 'validation')
    if sha((run / 'sources.json').read_bytes()) != state['sources_sha256']:
        raise CoreError('REPORT_SOURCES_CHANGED', 'validation')
    if 'artifacts' in state and artifact_hashes(run) != state['artifacts']:
        raise CoreError('REPORT_ARTIFACT_CHANGED', 'validation')
    return {'status': state['status'], 'run_id': state['run_id'], 'path': str(path),
            'report_sha256': state['report_sha256'], 'input_sha256': state['input_sha256'],
            'row_count': manifest['row_count'], 'generated_at': state['generated_at']}


def artifact_hashes(run):
    result = {}
    for folder in ('scoring', 'products', 'analysis'):
        for path in sorted((Path(run) / folder).rglob('*')):
            if path.is_symlink():
                raise CoreError('REPORT_PATH_INVALID', 'validation')
            if path.is_file():
                result[path.relative_to(run).as_posix()] = sha(path.read_bytes())
    return result


def record_failure(run, stage, code):
    with run_lock(run):
        state = read_json(Path(run) / 'run.json')
        if state['status'] == 'completed':
            raise CoreError('REPORT_ALREADY_COMPLETED', 'conflict')
        state.update(status='partial' if state['completed_products'] else 'failed',
                     stage=stage, error_code=code)
        atomic_json(Path(run) / 'run.json', state)

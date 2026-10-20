import hashlib
import html
import os
import re
from pathlib import Path
from uuid import uuid4

from xhs_platform.contracts.core import CoreError
from xhs_platform.reports.datasets.package import json_bytes, md_text, sha
from xhs_platform.reports.runs.contracts import Product, select_candidates, validate_report
from xhs_platform.reports.runs.files import atomic_json, read_json
from xhs_platform.reports.runs.lifecycle import run_lock, verify_report_files
from xhs_platform.reports.runs.snapshot import verify_input


def selection_from_candidate(path):
    path = Path(path)
    if (path.parent / 'scoring/results.json').is_file():
        verify_report_files(path.parent)
        result = read_json(path.parent / 'scoring/results.json')
        return select_candidates([Product(key=r['goods_id'], goods_id=r['goods_id'],
            keyword=r['keyword'], urgency=r['parts']['urgency'], score=r['parts']['total'])
            for r in result['candidates']])
    rows, urgency, columns = [], '通用', None
    for line in path.read_text().splitlines():
        if line.startswith('#'):
            urgency = next((tag for tag in ('立刻', '布局', '可入', '暂缓', '通用') if tag in line), '通用')
        if not line.strip().startswith('|'):
            continue
        cells = [html.unescape(s.strip()) for s in re.split(r'(?<!\\)\|', line.strip().strip('|'))]
        if '选品关键词' in cells and '总得分' in cells:
            columns = cells
            continue
        if columns and len(cells) == len(columns) and not all(re.fullmatch(r'[-: ]*', s) for s in cells):
            row = dict(zip(columns, cells))
            try:
                total = int(row['总得分'])
            except ValueError:
                raise CoreError('REPORT_CANDIDATE_INVALID', 'validation') from None
            rows.append(Product(key=f'candidate-{len(rows):06}', keyword=row['选品关键词'],
                                score=total, urgency=urgency))
    if not rows:
        raise CoreError('REPORT_EMPTY_CANDIDATE', 'business')
    return select_candidates(rows)


def product_filename(key):
    return hashlib.sha256(key.encode()).hexdigest()[:24] + '.md'


def save_product(run, key, draft, sources, decision):
    run = Path(run)
    with run_lock(run):
        verify_input(run)
        state = read_json(run / 'run.json')
        if state['status'] in ('completed', 'register_pending'):
            raise CoreError('REPORT_ALREADY_PUBLISHED', 'conflict')
        selected = {p['key']: p for p in state['request']['products']}
        if key not in selected:
            raise CoreError('REPORT_PRODUCT_NOT_SELECTED', 'validation')
        body = Path(draft).read_text()
        product = selected[key]
        if product['keyword'] not in body or product['goods_id'] and product['goods_id'] not in body:
            raise CoreError('REPORT_PRODUCT_IDENTITY_MISMATCH', 'validation')
        validate_report(body, 'analysis')
        if not sources or not all(s.get(k) for s in sources for k in ('url', 'title', 'accessed_at', 'supports')):
            raise CoreError('REPORT_EXTERNAL_SOURCES_REQUIRED', 'validation')
        if not all(decision.get(k) for k in ('stage', 'entry_time', 'reason')):
            raise CoreError('REPORT_DECISION_REQUIRED', 'validation')
        filename = product_filename(key)
        folder = run / 'products'
        folder.mkdir(exist_ok=True)
        hashes = {'body_sha256': sha(body.encode()), 'sources_sha256': sha(json_bytes(sources)),
                  'decision_sha256': sha(json_bytes(decision)), 'path': 'products/' + filename}
        previous = state['completed_products'].get(key)
        if previous:
            if previous != hashes:
                raise CoreError('REPORT_PRODUCT_CONFLICT', 'conflict')
            verify_products(run, state)
            return {'status': 'unchanged', 'key': key}
        path = folder / filename
        if path.exists() and sha(path.read_bytes()) != hashes['body_sha256']:
            raise CoreError('REPORT_PRODUCT_CONFLICT', 'conflict')
        if not path.exists():
            temp = folder / ('.draft-' + uuid4().hex)
            try:
                temp.write_text(body)
                os.link(temp, path)
            finally:
                temp.unlink(missing_ok=True)
        atomic_json(path.with_suffix('.sources.json'), sources)
        atomic_json(path.with_suffix('.decision.json'), decision)
        state['completed_products'][key] = hashes
        state.update(status='generating', stage='analysis')
        state.pop('error_code', None)
        atomic_json(run / 'run.json', state)
        return {'status': 'saved', 'key': key, 'completed': len(state['completed_products'])}


def verify_products(run, state):
    for key, item in state['completed_products'].items():
        from xhs_platform.reports.runs.files import safe_path
        p = safe_path(run, item['path'])
        for path, hash_name in ((p, 'body_sha256'), (p.with_suffix('.sources.json'), 'sources_sha256'),
                                (p.with_suffix('.decision.json'), 'decision_sha256')):
            if path.is_symlink() or sha(path.read_bytes()) != item[hash_name]:
                raise CoreError('REPORT_PRODUCT_CHANGED', 'validation')


def resume(run):
    run = Path(run)
    with run_lock(run):
        state = read_json(run / 'run.json')
        verify_input(run, require_current_skill=state['status'] not in ('completed', 'register_pending'))
        verify_products(run, state)
        remaining = [p for p in state['request']['products'] if p['key'] not in state['completed_products']]
        if state['status'] not in ('register_pending', 'completed'):
            stage = {'analysis': 'analysis', 'research': 'skill', 'survey': 'survey'}[state['request']['kind']]
            state.update(status='generating', stage=stage, attempt=state['attempt'] + 1)
            state.pop('error_code', None)
            atomic_json(run / 'run.json', state)
        return {'run_id': state['run_id'], 'status': state['status'], 'remaining_products': remaining,
                'completed_products': list(state['completed_products'])}


def merge(run):
    run = Path(run)
    with run_lock(run):
        state = read_json(run / 'run.json')
        verify_input(run, require_current_skill=state['status'] not in ('completed', 'register_pending'))
        verify_products(run, state)
        selected = state['request']['products']
        if state['status'] in ('register_pending', 'completed'):
            return Path(verify_report_files(run)['path'])
        if not selected or {p['key'] for p in selected} != set(state['completed_products']):
            raise CoreError('REPORT_ANALYSIS_INCOMPLETE', 'conflict')
        decisions = []
        sources = {}
        for p in selected:
            path = run / state['completed_products'][p['key']]['path']
            decisions.append((p, read_json(path.with_suffix('.decision.json'))))
            for source in read_json(path.with_suffix('.sources.json')):
                identity = source['url'], source['accessed_at']
                existing = sources.setdefault(identity, dict(source, supports=[]))
                existing['supports'] = sorted(set(existing['supports'] + source['supports']))
        ranked = sorted(decisions, key=lambda item: (item[1].get('priority', 1000), item[0]['key']))
        table = ['| 排名 | 产品 | 当前阶段 | 推荐入场时间 | 核心理由 |', '|---|---|---|---|---|']
        for i, (p, decision) in enumerate(ranked, 1):
            table.append('| ' + ' | '.join(md_text(v) for v in (i, p['keyword'], decision['stage'],
                         decision['entry_time'], decision['reason'])) + ' |')
        if len(selected) == 1:
            lines = [(run / state['completed_products'][selected[0]['key']]['path']).read_text()]
        else:
            lines = ['# 选品深度分析报告', '', f"生成日期口径：{state['request']['date']}；分析产品数：{len(selected)}；run_id：{run.name}",
                     '', '## 执行摘要', '', *table, '', '## 详细分析', '']
            for i, product in enumerate(selected, 1):
                lines += [f"### {i}. {md_text(product['keyword'])}", '',
                          (run / state['completed_products'][product['key']]['path']).read_text(), '', '---', '']
            lines += ['## 优先级排序表', '', *table]
        draft = run / 'draft.md'
        draft.write_text('\n'.join(lines) + '\n')
        validate_report(draft.read_text(), 'analysis', len(selected))
        source_data = read_json(run / 'sources.json')
        source_data['external'] = list(sources.values())
        atomic_json(run / 'sources.json', source_data)
        return draft

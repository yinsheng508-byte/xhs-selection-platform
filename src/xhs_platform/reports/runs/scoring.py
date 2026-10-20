"""Local deterministic Skill arithmetic, never a platform scoring API."""

import hashlib
from decimal import Decimal
from pathlib import Path

from xhs_platform.contracts.core import CoreError
from xhs_platform.reports.datasets.package import md_text, survey_rows
from xhs_platform.reports.runs.contracts import Product, RunRequest, select_candidates
from xhs_platform.reports.runs.files import atomic_json, read_json
from xhs_platform.reports.runs.snapshot import verify_input

VERSION = 'xuan-pin-survey-v1'
NOISE = ('贴纸', '手账', '覆膜', '封口纸', '追星', '出卡', '打包材料', '文创set', '试吃',
         '花束', '绕线', '绿植', '饰品', '清关', 'DHL', '报关', 'FedEx', 'UPS', 'EMS进口',
         '材料包', '硬件', '手工diy', '簪花学士帽', '纸质送到家')


def number(value):
    if value in (None, ''):
        return None
    result = Decimal(str(value))
    if not result.is_finite() or result < 0:
        raise CoreError('REPORT_NUMERIC_INVALID', 'validation')
    return result


def threshold(value, levels):
    return next((score for minimum, score in levels if value >= Decimal(str(minimum))), 0)


def score(row, season=None):
    sales, fans, price, reviews, months = [number(row.get(k)) for k in (
        '商品销量', '店铺粉丝数', '商品价格', '好评人数', '近3个月销量')]
    if months is not None:
        recent = threshold(months, [(3000, 30), (1000, 26), (500, 21), (200, 15), (50, 9), (0, 4)])
        recent_origin = 'sales_last_3_months'
    elif reviews is not None:
        recent = threshold(reviews * Decimal('1.15'), [(300, 22), (100, 17), (50, 12), (0, 6)])
        recent_origin = 'reviews_estimate_1.15'
    elif sales is not None:
        recent = threshold(sales, [(5000, 12), (1000, 9), (300, 6), (0, 3)])
        recent_origin = 'cumulative_sales_fallback'
    else:
        recent, recent_origin = 0, 'missing'
    if fans is None:
        low = 2
    elif sales is not None:
        conditions = [(200, 100, 20), (500, 200, 18), (1000, 500, 16), (2000, 800, 14),
                      (3000, 1000, 11), (5000, 1500, 8), (8000, 2000, 5)]
        low = next((value for maximum, minimum, value in conditions
                    if fans <= maximum and sales >= minimum),
                   1 if fans > 20000 else 3 if fans > 10000 else 4)
    else:
        low = 1 if fans > 20000 else 3 if fans > 10000 else 0
    bonus = 0
    if sales is not None and fans is not None and fans > 0:
        bonus = 2 if sales / fans >= 5 else 1 if sales / fans >= 2 else 0
    unit_price = 0
    if price is not None:
        if price < 5:
            unit_price = 3
        elif price < Decimal('9.9'):
            unit_price = 6
        elif price < 30:
            unit_price = 10
        elif price < 60:
            unit_price = 9
        elif price < 99:
            unit_price = 8
        elif price <= 199:
            unit_price = 5
        else:
            unit_price = 2
    penalty = 0
    if fans is not None and sales is not None:
        if fans > 10000 and sales > 5000:
            penalty = -10
        elif fans > 5000 and sales > 10000:
            penalty = -8
    season = season or {'group': '通用', 'score': 0, 'order': 11, 'urgency': '通用'}
    return {'time': season['score'], 'recent': recent, 'recent_origin': recent_origin,
            'low_fan_base': low, 'ratio_bonus': bonus, 'price': unit_price, 'penalty': penalty,
            'total': season['score'] + recent + low + bonus + unit_price + penalty,
            'group': season['group'], 'group_order': season['order'], 'urgency': season['urgency']}


def season_for(title, plan):
    for rule in plan.get('rules', []):
        if not (0 <= rule['score'] <= 40 and rule['urgency'] in ('立刻', '布局', '可入', '暂缓', '通用')):
            raise CoreError('REPORT_SEASON_INVALID', 'validation')
        if any(word in title for word in rule['keywords']):
            return rule
    return None


def evaluate(rows, *, season_plan=None, keyword_map=None):
    plan = season_plan or {}
    keyword_map = keyword_map or {}
    scored, rejected, winners, seen = [], [], {}, set()
    for source in rows:
        id = source['goods_id']
        if id in seen:
            continue  # A02 packages can overlap by explicit product keyword.
        seen.add(id)
        title = source.get('商品名称') or ''
        reason = 'missing_title' if not title else next((word for word in NOISE if word in title), None)
        if reason:
            rejected.append({'goods_id': id, 'reason': reason})
            continue
        row = {'source': source, 'goods_id': id, 'keyword': keyword_map.get(id, title),
               'parts': score(source, season_for(title, plan))}
        scored.append(row)
        prefix = title[:35]
        prior = winners.get(prefix)
        if prior is None or (-row['parts']['total'], id) < (-prior['parts']['total'], prior['goods_id']):
            winners[prefix] = row
    kept_ids = {r['goods_id'] for r in winners.values()}
    duplicate_map = [{'goods_id': r['goods_id'], 'kept_goods_id': winners[r['source']['商品名称'][:35]]['goods_id']}
                     for r in scored if r['goods_id'] not in kept_ids]
    ordered = sorted(winners.values(), key=lambda r: (r['parts']['group_order'],
                     -r['parts']['total'], r['goods_id']))
    target = max(10, len(ordered) // 10)
    candidates = ordered[:target]
    products = [Product(key=r['goods_id'], goods_id=r['goods_id'], keyword=r['keyword'],
                        urgency=r['parts']['urgency'], score=r['parts']['total']) for r in candidates]
    return {'version': VERSION, 'season_plan': plan, 'scored': scored, 'rejected': rejected,
            'duplicate_map': duplicate_map, 'candidates': candidates,
            'deep_selection': [p.model_dump(mode='json') for p in select_candidates(products)],
            'stats': {'input_unique': len(seen), 'noise_or_missing': len(rejected),
                      'duplicates': len(duplicate_map), 'valid_unique': len(ordered),
                      'candidate_target': target, 'candidate_actual': len(candidates)}}


def survey(run):
    run = Path(run)
    manifest = verify_input(run)
    request = RunRequest.model_validate(read_json(run / 'input/request.json'))
    if read_json(run / 'run.json')['status'] in ('completed', 'register_pending'):
        raise CoreError('REPORT_ALREADY_PUBLISHED', 'conflict')
    if request.kind != 'survey':
        raise CoreError('REPORT_KIND_INVALID', 'validation')
    rows = []
    independent_notes = {}
    for entry in manifest['packages']:
        data = read_json(run / 'input' / entry['path'] / 'dataset.json')
        rows.extend(survey_rows(data))
        for note in data.get('notes', []):
            independent_notes[note['note_id']] = note
    result = evaluate(rows, season_plan=request.season_plan, keyword_map=request.candidate_keywords)
    if not result['candidates']:
        raise CoreError('REPORT_EMPTY_SURVEY', 'business')
    result['script_sha256'] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    result['input_sha256'] = read_json(run / 'run.json')['input_sha256']
    atomic_json(run / 'scoring/results.json', result)
    lines = [f'# 选品候选清单：{request.title}', '', '## 数据说明', '',
             f'生成日期口径：{request.date}（Asia/Shanghai）；数据截止：{manifest["data_cutoff_at"]}。',
             (f'范围：{"全库未软删除商品" if request.all_library else "指定范围"}；唯一商品{result["stats"]["input_unique"]}；'
             f'去噪/缺标题{result["stats"]["noise_or_missing"]}；同名前35字去重{result["stats"]["duplicates"]}；'
             f'有效N={result["stats"]["valid_unique"]}；目标候选{result["stats"]["candidate_target"]}；'
             f'实际候选{result["stats"]["candidate_actual"]}。'),
             '累计销量不是近3个月销量；近3月/好评缺失时只按原总销量兜底。',
             '原始精度、字段时间与来源见冻结质量表，缺失粉丝不补0；Skill评分与平台低粉榜分别判断。',
             '逐行分项、去重映射、候选身份：scoring/results.json（相对本报告运行目录）。',
             '数据包版本与完整性：' + '; '.join(f'{p["data_origin"]} / {p["versions"]} / complete={p["complete"]}' for p in manifest['packages']), '']
    current = None
    for i, row in enumerate(result['candidates'], 1):
        parts, source = row['parts'], row['source']
        if parts['group'] != current:
            current = parts['group']
            lines += [f'## {current}｜{parts["urgency"]}', '',
                      '| 序号 | 商品完整名称 | 单价 | 总销量 | 店铺粉丝 | 低粉高销分 | 总得分 | 选品关键词 |',
                      '|---|---|---|---|---|---|---|---|']
        values = (i, source['商品名称'], source['商品价格'], source['商品销量'],
                  source['店铺粉丝数'] if source['店铺粉丝数'] is not None else '缺失',
                  parts['low_fan_base'] + parts['ratio_bonus'], parts['total'], row['keyword'])
        lines.append('| ' + ' | '.join(md_text(v) for v in values) + ' |')
    if independent_notes:
        lines += ['', '## 同关键词笔记观察（独立证据）', '',
                  '以下笔记来自同关键词采集，只用于内容观察；未验证与任何商品关联，不参与商品评分。',
                  '| 笔记ID | 标题 | 作者 | 点赞 | 收藏 | 详情层级 |',
                  '|---|---|---|---|---|---|']
        for note in sorted(independent_notes.values(), key=lambda item: item['note_id']):
            lines.append('| ' + ' | '.join(md_text(v) for v in (
                note['note_id'], note.get('title'), note.get('author_name'),
                note.get('likes_count'), note.get('collects_count'),
                note.get('detail_level'))) + ' |')
    lines += ['', '## 评分附录', '',
              '五维原规则：时节40、近期活跃30、低粉高销20、客单价10及高粉高销惩罚；比例加成保留原叠加。',
              '时节按本次日期显式评估；无明确节点的商品归通用0分，不套用6月样例。',
              '活跃采用近3月→好评×1.15→累计销量兜底；真实0保留。粉丝缺失2分；粉丝0不执行除法加成。',
              '价格分段采用左闭右开，199仍在99～199档；缺价格/销量不补0或造分。',
              '每品分项和采用路径完整保存在scoring/results.json，可按goods_id复核。',
              '', '## 使用说明', '',
              '候选用于继续验证。只对冻结deep_selection中的高价值候选或用户指定对象做深度分析，不自动扩监控。',
              '候选数=max(10,N//10)，不足按实际，不把候选清单截成Top10；Top10仅用于后续深析。',
              '本次内部数值来自选定快照，不能说明市场总量或当下趋势。']
    draft = run / 'draft.md'
    draft.write_text('\n'.join(lines) + '\n')
    return draft, result

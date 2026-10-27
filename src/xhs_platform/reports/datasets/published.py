"""Formal export/AI input reads frozen business values with current revocations."""
from sqlalchemy import select
from xhs_platform.contracts.core import CoreError
from xhs_platform.display.service import resolve
from xhs_platform.web_query.monitor_models import MonitorItem
from xhs_platform.workbench.visibility import visible_base
from .models import empty_sections


def read_published(conn,request):
    from .reader import Queries,source_sha
    from xhs_platform.catalog.links import monitor_links
    from xhs_platform.web_query.pagination import decimal_row
    if any([request.keyword,request.task_id,request.discovered_from,request.discovered_to,
            request.history_from,request.history_to,request.as_of,request.batch_id,request.sheet]):
        raise CoreError('PUBLISHED_EXPORT_SCOPE_UNSUPPORTED','validation',message='正式版请使用对象、店铺、名称、价格或销量范围；来源研究使用candidate')
    edition=resolve(conn,request.dataset_id)
    q=Queries(conn);saved=dict(conn.info)
    try:
        conn.info['display_dataset']=edition
        conn.info['include_collected']=True
        conn.info['workbench_visibility']={'single':True,'catalog':False,'primary':conn,
            'account':{'id':-1,'role':'operator'},'members':{},'bases':{}}
        goods=visible_base(conn,'goods');query=select(goods)
        if request.goods_ids or request.seller_ids:
            from sqlalchemy import or_
            query=query.where(or_(goods.c.platform_id.in_(request.goods_ids),goods.c.seller_id.in_(request.seller_ids)))
        if request.title_contains:
            escaped=request.title_contains.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')
            query=query.where(goods.c.name.ilike('%'+escaped+'%',escape='\\'))
        if request.sales_min is not None:query=query.where(goods.c.current_sales>=request.sales_min)
        if request.price_max is not None:query=query.where(goods.c.current_price<=request.price_max)
        raw=q.rows(query.order_by(goods.c.platform_id).limit(request.limit+1))
        truncated=len(raw)>request.limit
        if truncated and not request.allow_partial:raise CoreError('EXPORT_LIMIT_EXCEEDED','validation')
        selected=[MonitorItem.model_validate(monitor_links('goods',decimal_row(r))).model_dump() for r in raw[:request.limit]]
        sellers={r['seller_id'] for r in selected if r['seller_id']}|set(request.seller_ids)
        shops=visible_base(conn,'shop')
        shop_rows=[MonitorItem.model_validate(monitor_links('shop',decimal_row(r))).model_dump() for r in q.rows(select(shops).where(shops.c.platform_id.in_(sellers)).order_by(shops.c.platform_id))]
    finally:
        conn.info.clear();conn.info.update(saved)
    data=empty_sections()
    def project(row,kind):
        key='goods_id' if kind=='goods' else 'seller_id'
        quality={}
        for field,value,time,precision in [('sales',row['current_sales'],row['current_observed_at'],row['sales_precision']),
            ('fans',row['current_fans'],row['fans_observed_at'],'exact' if row['current_fans'] is not None else 'missing'),
            ('price',row['current_price'],row['price_observed_at'],'exact' if row['current_price'] is not None else 'missing'),
            ('estimated_24h_growth',row['estimated_24h_growth'],row['growth_observed_at'],row['input_precision'])]:
            quality[field]={'field_status':'present' if value is not None else 'missing','precision':precision,
                'observed_at':time,'missing_reason':row['ineligible_reason'] if field=='estimated_24h_growth' else None,
                'value_origin':'derived' if field=='estimated_24h_growth' else 'platform_observation',
                'calculation_version':edition['calculation_version']}
        return row|{key:row['platform_id'],'title':row['name'],'field_quality':quality,
                    'missing_fields':[f for f,v in quality.items() if v['field_status']=='missing']}
    data['goods']=[project(r,'goods') for r in selected]
    data['shops']=[project(r,'shop') for r in shop_rows]
    data['growth_metrics']=[{'target_type':kind,'target_platform_id':r['platform_id'],
        'calculation_version':edition['calculation_version'],'estimated_24h_growth':r['estimated_24h_growth'],
        'ineligible_reason':r['ineligible_reason'],'policy_context':r['metric_context']} for kind,rows in [('goods',selected),('shop',shop_rows)] for r in rows]
    data.update(stage='published',dataset_id=str(edition['id']),data_cutoff_at=edition['cutoff'],
        published_at=edition['published_at'],data_origin='postgresql',export_scope='published-edition',
        versions={'C3':edition['calculation_version'],'C3_state':'published','calculation':edition['calculation_version'],'source_sha':source_sha()},
        filters=request.model_dump(mode='json'),complete=not truncated,coverage_complete=not edition['report'].get('partial',False),
        coverage_gaps=['edition_partial'] if edition['report'].get('partial') else [],truncated=truncated,
        requested_time_range={'from':None,'to':edition['cutoff']},actual_time_ranges={},
        unmatched={'goods_ids':sorted(set(request.goods_ids)-{r['goods_id'] for r in data['goods']})},
        not_exported={},rank_scope={'scope':'published-edition','available':True,'dataset_id':str(edition['id'])},
        query_sql='BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;\n'+'\n'.join(q.statements)+'\nCOMMIT;\n',query_params=q.params)
    return data

"""Finite offline projection repair from original current product responses; no fetching."""
import hashlib,json
from pathlib import Path
from sqlalchemy import select,func,insert
from xhs_platform.db.catalog_schema import goods,evidence_files,operation_audits
from .schema import goods_monitor_observations as obs,goods_monitor_targets as targets
from .parsers.goods import parse_goods
from .observations import _project_fans


def rebuild_fans(engine,root,*,apply=False):
    root=Path(root).resolve()
    with engine.connect() as c:
        newest=select(obs,func.row_number().over(partition_by=obs.c.goods_id,
            order_by=[obs.c.producer_observed_at.desc(),obs.c.id.desc()]).label('rn')).join(targets,
                targets.c.goods_id==obs.c.goods_id).where(targets.c.status=='active',obs.c.origin=='native_monitor',
                    obs.c.fetch_status.in_(('success','partial_success')),obs.c.sales_value.is_not(None)).subquery()
        rows=list(c.execute(select(newest,evidence_files.c.relative_path,goods.c.seller_id.label('catalog_seller'),
            goods.c.current_fields_meta).join(goods,goods.c.goods_id==newest.c.goods_id)
            .outerjoin(evidence_files,evidence_files.c.id==newest.c.evidence_ref).where(newest.c.rn==1)).mappings())
    candidates={};counts={'objects':len(rows),'missing_body':0,'hash_mismatch':0,'identity_rejected':0,'parsed_exact':0}
    for row in rows:
        path=(root/row['relative_path']).resolve() if row['relative_path'] else None
        if not path or not path.is_relative_to(root) or not path.is_file():counts['missing_body']+=1;continue
        body=path.read_bytes()
        if hashlib.sha256(body).hexdigest()!=row['response_sha256']:counts['hash_mismatch']+=1;continue
        result=parse_goods(body,row['goods_id']);p=result.payload
        if (not p or not p.seller_id or p.seller_id!=row['catalog_seller']
                or row['current_fields_meta'].get('seller_id_conflict')):
            counts['identity_rejected']+=1;continue
        if p.fans.precision!='exact' or p.fans.value is None:continue
        counts['parsed_exact']+=1
        candidate={'seller_id':p.seller_id,'value':p.fans.value,'at':row['producer_observed_at'],
            'key':row['observation_key'],'observation_id':row['id']}
        old=candidates.get(p.seller_id)
        if old is None or candidate['at']>old['at']:candidates[p.seller_id]=candidate
        elif candidate['at']==old['at'] and candidate['value']!=old['value']:
            # Both same-time candidates must reach the shared conflict rule.
            old['conflict_value']=candidate['value'];old['conflict_key']=candidate['key']
    values=sorted(candidates.values(),key=lambda r:r['seller_id'])
    manifest=hashlib.sha256(json.dumps(values,default=str,sort_keys=True).encode()).hexdigest()
    if apply:
        with engine.begin() as c:
            for r in values:
                _project_fans(c,r['seller_id'],r['value'],'goods_detail',r['at'],r['key'])
                if 'conflict_value' in r:_project_fans(c,r['seller_id'],r['conflict_value'],'goods_detail',r['at'],r['conflict_key'])
            c.execute(insert(operation_audits).values(operation_type='monitor_fans_projection_rebuild',actor_type='operator',
                target_type='shop',target_ref=manifest,summary=json.dumps(counts|{'shops':len(values),'manifest_sha256':manifest}),
                affected_rows=len(values),result='success'))
    return counts|{'shops':len(values),'manifest_sha256':manifest,'applied':apply,'platform_http':0}

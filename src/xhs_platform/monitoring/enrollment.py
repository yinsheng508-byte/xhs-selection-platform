"""One product→independent shop association contract, preserving operator control."""
from sqlalchemy import select,update,func
from xhs_platform.db.catalog_schema import goods,shops
from .schema import goods_monitor_targets,shop_monitor_targets
from .targets import add_target,_source


def associate_shop(conn,goods_id,*,at=None,queue=True):
    at=at or conn.scalar(select(func.clock_timestamp()))
    target=conn.execute(select(goods_monitor_targets).where(goods_monitor_targets.c.goods_id==goods_id)).mappings().first()
    if not target or target['status']!='active':return {'status':'goods_controlled','seller_id':None}
    conn.execute(update(goods_monitor_targets).where(goods_monitor_targets.c.goods_id==goods_id).values(include_shop=True))
    row=conn.execute(select(goods.c.seller_id,goods.c.current_fields_meta).where(goods.c.goods_id==goods_id)).mappings().one()
    seller=row['seller_id']
    if not seller:return {'status':'seller_unknown','seller_id':None}
    if row['current_fields_meta'].get('seller_id_conflict'):
        return {'status':'seller_conflict','seller_id':seller}
    deleted=conn.scalar(select(shops.c.deleted_at).where(shops.c.seller_id==seller))
    if deleted:return {'status':'shop_deleted','seller_id':seller}
    added=add_target(conn,'shop',seller,add_source='goods_shop',source_goods_id=goods_id)
    _source(conn,'shop',seller,'goods_shop',goods_id)
    state=conn.scalar(select(shop_monitor_targets.c.status).where(shop_monitor_targets.c.seller_id==seller))
    task_id=None
    if state=='active' and queue:
        from xhs_platform.workbench.service import ensure_initial
        task_id=ensure_initial(conn,'shop',seller,at)
    return {'status':state,'seller_id':seller,'added':added,'task_id':str(task_id) if task_id else None}


def association_preview(conn,ids):
    rows=conn.execute(select(goods_monitor_targets.c.goods_id,goods_monitor_targets.c.include_shop,
        goods.c.seller_id,shop_monitor_targets.c.status.label('shop_status')).join(goods,goods.c.goods_id==goods_monitor_targets.c.goods_id)
        .outerjoin(shop_monitor_targets,shop_monitor_targets.c.seller_id==goods.c.seller_id)
        .where(goods_monitor_targets.c.status=='active',goods_monitor_targets.c.goods_id.in_(ids)).order_by(goods_monitor_targets.c.goods_id)).mappings()
    return [dict(r)|{'reason':'seller_unknown' if not r['seller_id'] else 'missing_shop' if not r['shop_status']
        else 'shop_controlled' if r['shop_status']!='active' else 'legacy_flag' if not r['include_shop'] else 'complete'} for r in rows]

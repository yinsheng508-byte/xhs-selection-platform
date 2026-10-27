"""Preserve existing shared membership without publishing the whole catalog."""
from alembic import op
from sqlalchemy import text
from xhs_platform.workbench.schema import catalog_visibility

revision = "0014_catalog_visibility"
down_revision = "0013_growth_inputs"
branch_labels = None
depends_on = None


def upgrade():
    conn = op.get_bind()
    catalog_visibility.create(conn, checkfirst=True)
    conn.execute(text("""
        INSERT INTO workbench_catalog_visibility(target_type,platform_id,status,reason)
        SELECT 'goods',g.goods_id,'shared','legacy shared membership'
        FROM goods g LEFT JOIN goods_monitor_targets t USING(goods_id)
        WHERE g.deleted_at IS NULL AND coalesce(t.status,'collected')<>'removed'
        AND g.goods_id IN (SELECT platform_id FROM workbench_watchlists WHERE target_type='goods'
            UNION SELECT goods_id FROM goods_monitor_targets WHERE add_source='server_catalog')
        ON CONFLICT DO NOTHING
    """))
    conn.execute(text("""
        INSERT INTO workbench_catalog_visibility(target_type,platform_id,status,reason)
        SELECT 'shop',s.seller_id,'shared','legacy shared membership'
        FROM shops s LEFT JOIN shop_monitor_targets t USING(seller_id)
        WHERE s.deleted_at IS NULL AND coalesce(t.status,'collected')<>'removed'
        AND s.seller_id IN (
            SELECT platform_id FROM workbench_watchlists WHERE target_type='shop'
            UNION SELECT seller_id FROM shop_monitor_targets WHERE add_source='server_catalog'
            UNION SELECT g.seller_id FROM goods g WHERE g.seller_id IS NOT NULL AND g.goods_id IN (
                SELECT platform_id FROM workbench_watchlists WHERE target_type='goods'
                UNION SELECT goods_id FROM goods_monitor_targets WHERE add_source='server_catalog'))
        ON CONFLICT DO NOTHING
    """))


def downgrade():
    raise RuntimeError("Retain display eligibility; use application rollback")

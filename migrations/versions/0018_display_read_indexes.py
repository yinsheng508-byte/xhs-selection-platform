"""Keep permission deny sets and ordinary published-list reads on small indexes."""
from alembic import op
from xhs_platform.db.catalog_schema import goods,shops
from xhs_platform.display.schema import items
from xhs_platform.workbench.schema import catalog_visibility
revision='0018_display_read_indexes'
down_revision='0017_request_audit_index'
branch_labels=None
depends_on=None

def upgrade():
    conn=op.get_bind()
    for table,name in ((goods,'ix_goods_deleted_id'),(shops,'ix_shops_deleted_id'),
                       (catalog_visibility,'ix_catalog_visibility_denied'),(items,'ix_display_sales_visible')):
        next(i for i in table.indexes if i.name==name).create(conn,checkfirst=True)

def downgrade():
    pass  # Additive indexes remain compatible with the previous application.

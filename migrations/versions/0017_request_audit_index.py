"""Bound per-object budget lookups without changing their durable accounting."""
from alembic import op
from xhs_platform.db.catalog_schema import operation_audits
revision='0017_request_audit_index'
down_revision='0016_display_hot_fields'
branch_labels=None
depends_on=None

def upgrade():
    next(i for i in operation_audits.indexes if i.name=='ix_audit_operation_target_time').create(op.get_bind(),checkfirst=True)

def downgrade():
    pass  # The additive operational index is safe across application rollback.

"""Append-only historical provenance; no existing business values are rewritten."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = '0012_monitor_history'
down_revision = '0011_workbench_favorites'
branch_labels = None
depends_on = None


def upgrade():
    bind=op.get_bind()
    for name, key in [('goods_monitor_observations', 'goods_id'),
                      ('shop_monitor_observations', 'seller_id')]:
        # Older bootstrap migrations instantiate current metadata on a fresh DB.
        columns={c['name'] for c in sa.inspect(bind).get_columns(name)}
        if 'origin' not in columns:
            op.add_column(name, sa.Column('origin', sa.Text(), nullable=False, server_default='native_monitor'))
        if 'source_context' not in columns:
            op.add_column(name, sa.Column('source_context', JSONB(), nullable=False, server_default='{}'))
        index='ix_'+name+'_sampling'
        if index not in {i['name'] for i in sa.inspect(bind).get_indexes(name)}:
            op.create_index(index, name, [key, 'producer_observed_at', 'id'])
    if 'ix_operation_history_receipts' not in {i['name'] for i in sa.inspect(bind).get_indexes('operation_audits')}:
        op.create_index('ix_operation_history_receipts', 'operation_audits', ['operation_type','target_ref','id'])


def downgrade():
    raise RuntimeError('Historical facts must be preserved; use a compatible application, not downgrade')

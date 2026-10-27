"""Versioned calculation inputs and frozen display quality context.

Revision ID: 0019_monitor_policy_context
Revises: 0018_display_read_indexes
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
revision='0019_monitor_policy_context'
down_revision='0018_display_read_indexes'
branch_labels=None
depends_on=None


def upgrade():
    for name,column in [('growth_metrics','policy_context'),('display_items','metric_context')]:
        if column not in {c['name'] for c in sa.inspect(op.get_bind()).get_columns(name)}:
            op.add_column(name,sa.Column(column,postgresql.JSONB(),nullable=False,server_default=sa.text("'{}'::jsonb")))


def downgrade():
    raise RuntimeError('Policy evidence must be retained; use a same-head compatible rollback image')

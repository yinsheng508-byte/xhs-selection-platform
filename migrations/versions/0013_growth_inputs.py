"""Record immutable input identities without rewriting old metric rows."""
import sqlalchemy as sa
from alembic import op

revision='0013_growth_inputs'
down_revision='0012_monitor_history'
branch_labels=None
depends_on=None


def upgrade():
    if 'input_digest' not in {c['name'] for c in sa.inspect(op.get_bind()).get_columns('growth_metrics')}:
        op.add_column('growth_metrics',sa.Column('input_digest',sa.Text(),nullable=True))


def downgrade():
    raise RuntimeError('Retain historical metric versions; use application rollback')

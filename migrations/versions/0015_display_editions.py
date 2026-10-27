"""Stable published editions; source facts and personal relations stay independent."""
from alembic import op
from xhs_platform.display.schema import datasets, items
revision='0015_display_editions'
down_revision='0014_catalog_visibility'
branch_labels=None
depends_on=None

def upgrade():
    datasets.create(op.get_bind(),checkfirst=True)
    items.create(op.get_bind(),checkfirst=True)

def downgrade():
    raise RuntimeError('Use application/pointer rollback; retain published edition references')

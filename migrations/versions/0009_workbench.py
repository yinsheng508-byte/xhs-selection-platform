"""Invited workbench identities, sessions and submission receipts."""

from alembic import op
from xhs_platform.workbench.schema import TABLES

revision = "0009_workbench"
down_revision = "0008_product_categories"
branch_labels = None
depends_on = None


def upgrade():
    for table in TABLES:
        table.create(op.get_bind())


def downgrade():
    for table in reversed(TABLES):
        table.drop(op.get_bind())

"""Persistent receipts survive lost HTTP responses."""

from alembic import op

from xhs_platform.db.receipt_schema import receipts

revision = "0003_receipts"
down_revision = "0002_tasks"
branch_labels = None
depends_on = None


def upgrade():
    receipts.create(op.get_bind())


def downgrade():
    receipts.drop(op.get_bind())

"""Integrate monitor membership, immutable observations, covers and growth metrics."""

from alembic import op

from xhs_platform.monitoring.schema import MONITOR_TABLES

revision = "0004_monitoring"
down_revision = "0003_receipts"
branch_labels = None
depends_on = None


def upgrade():
    for table in MONITOR_TABLES:
        table.create(op.get_bind())


def downgrade():
    for table in reversed(MONITOR_TABLES):
        table.drop(op.get_bind())

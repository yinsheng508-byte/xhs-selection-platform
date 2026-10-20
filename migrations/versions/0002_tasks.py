"""Tasks, attempts and resource-fenced leases."""

from alembic import op

from xhs_platform.db.task_schema import TASK_TABLES

revision = "0002_tasks"
down_revision = "0001_catalog"
branch_labels = None
depends_on = None
FKS = [
    ("source_hits", "task_id", "tasks"),
    ("evidence_files", "task_id", "tasks"),
    ("collection_observations", "task_id", "tasks"),
    ("collection_observations", "shard_id", "task_shards"),
    ("collection_observations", "attempt_id", "task_attempts"),
    ("collection_observations", "agent_id", "agents"),
]


def upgrade():
    for table in TASK_TABLES:
        table.create(op.get_bind())
    for table, col, target in FKS:
        op.create_foreign_key(
            f"fk_{table}_{col}", table, target, [col], ["id"], ondelete="RESTRICT"
        )


def downgrade():
    for table, col, target in reversed(FKS):
        op.drop_constraint(f"fk_{table}_{col}", table, type_="foreignkey")
    for table in reversed(TASK_TABLES):
        table.drop(op.get_bind())

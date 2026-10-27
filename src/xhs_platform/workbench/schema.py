from sqlalchemy import Boolean, CheckConstraint, Column, Date, ForeignKey, Index, Integer, Table
from sqlalchemy.dialects.postgresql import UUID

from xhs_platform.db.catalog_schema import c, dt, identity, metadata

accounts = Table(
    "workbench_accounts",
    metadata,
    identity(),
    c("username", nullable=False, unique=True),
    c("password_hash", nullable=False),
    c("role", nullable=False, server_default="student"),
    c("enabled", Boolean, nullable=False, server_default="true"),
    c("failed_logins", Integer, nullable=False, server_default="0"),
    dt("locked_until"),
    dt("created_at", True, nullable=False),
    CheckConstraint("role IN ('student','operator')"),
)
sessions = Table(
    "workbench_sessions",
    metadata,
    c("token_hash", primary_key=True),
    Column("account_id", ForeignKey(accounts.c.id), nullable=False),
    dt("expires_at", nullable=False),
    dt("created_at", True, nullable=False),
    Index("ix_workbench_session_account", "account_id"),
)
submissions = Table(
    "workbench_submissions",
    metadata,
    c("id", UUID, primary_key=True),
    Column("account_id", ForeignKey(accounts.c.id), nullable=False),
    c("idempotency_key", nullable=False),
    c("target_type", nullable=False),
    c("platform_id", nullable=False),
    c("canonical_url", nullable=False),
    c("quota_day", Date, nullable=False),
    c("quota_state", nullable=False, server_default="reserved"),
    c("status", nullable=False, server_default="pending"),
    Column("task_id", UUID, ForeignKey("tasks.id")),
    c("seller_id"),
    c("error_code"),
    dt("created_at", True, nullable=False),
    dt("updated_at", True, nullable=False),
    Index("uq_workbench_submit_key", "account_id", "idempotency_key", unique=True),
    Index("ix_workbench_quota", "account_id", "quota_day", "quota_state"),
    CheckConstraint("quota_state IN ('reserved','used','released','free')"),
    CheckConstraint("target_type IN ('goods','shop')"),
)
TABLES = [accounts, sessions, submissions]

# New tables stay separate: revision 0009 must retain its original three tables.
profiles = Table(
    "workbench_profiles",
    metadata,
    Column("account_id", ForeignKey(accounts.c.id), primary_key=True),
    c("display_name", nullable=False),
)
watchlists = Table(
    "workbench_watchlists",
    metadata,
    Column("account_id", ForeignKey(accounts.c.id), primary_key=True),
    c("target_type", primary_key=True),
    c("platform_id", primary_key=True),
    c("private_only", Boolean, nullable=False, server_default="true"),
    dt("created_at", True, nullable=False),
    CheckConstraint("target_type IN ('goods','shop')"),
    Index("ix_workbench_watch_target", "target_type", "platform_id"),
)
PERSONAL_TABLES = [profiles, watchlists]


favorites = Table(
    "workbench_favorites",
    metadata,
    Column("account_id", ForeignKey(accounts.c.id), primary_key=True),
    c("target_type", primary_key=True),
    c("platform_id", primary_key=True),
    dt("created_at", True, nullable=False),
    CheckConstraint("target_type IN ('goods','shop')"),
)

catalog_visibility = Table(
    "workbench_catalog_visibility", metadata,
    c("target_type", primary_key=True),
    c("platform_id", primary_key=True),
    c("status", nullable=False, server_default="shared"),
    c("reason"),
    dt("updated_at", True, nullable=False),
    CheckConstraint("target_type IN ('goods','shop')"),
    CheckConstraint("status IN ('shared','pending','withdrawn')"),
)
Index('ix_catalog_visibility_denied',catalog_visibility.c.target_type,catalog_visibility.c.platform_id,
    postgresql_where=catalog_visibility.c.status!='shared')

"""All current Core metadata, for migration tooling and downstream modules."""

from xhs_platform.db.catalog_schema import Base, metadata
from xhs_platform.db.receipt_schema import receipts
from xhs_platform.db.task_schema import agents, attempts, shards, tasks

__all__ = ["Base", "agents", "attempts", "metadata", "receipts", "shards", "tasks"]

import xhs_platform.keywords.schema  # register keyword roots metadata
import xhs_platform.categories.schema  # register optional product category metadata
import xhs_platform.workbench.schema  # noqa: F401 -- invited users and durable submission receipts
import xhs_platform.mobile.notes.schema  # register note relations metadata
import xhs_platform.monitoring.schema  # register shared metadata without circular symbol access
import xhs_platform.reports.registry.schema  # noqa: F401 -- register analysis_reports metadata

import xhs_platform.mobile.comments.schema  # noqa: F401 -- register independent comment projections

import xhs_platform.display.schema  # stable published business editions

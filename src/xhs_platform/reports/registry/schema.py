from sqlalchemy import Column, DateTime, Index, Integer, Table, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID

from xhs_platform.db.catalog_schema import Base

analysis_reports = Table(
    'analysis_reports', Base.metadata,
    Column('report_id', UUID(as_uuid=False), primary_key=True),
    Column('report_type', Text, nullable=False),
    Column('title', Text, nullable=False),
    Column('input_summary', JSONB, nullable=False),
    Column('data_cutoff_at', DateTime(timezone=True)),
    Column('report_path', Text, nullable=False),
    Column('report_sha256', Text, nullable=False),
    Column('input_manifest_path', Text, nullable=False),
    Column('input_sha256', Text, nullable=False),
    Column('sources_path', Text, nullable=False),
    Column('sources_sha256', Text, nullable=False),
    Column('skill_name', Text, nullable=False),
    Column('skill_version', Text, nullable=False),
    Column('release_sha256', Text, nullable=False),
    Column('report_version', Integer, nullable=False),
    Column('generated_at', DateTime(timezone=True), nullable=False),
    Column('registered_at', DateTime(timezone=True), nullable=False),
    Column('previous_report_id', UUID(as_uuid=False)),
)
Index('ix_analysis_reports_generated', analysis_reports.c.generated_at,
      analysis_reports.c.report_id)

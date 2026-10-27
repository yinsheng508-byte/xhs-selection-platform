from sqlalchemy import BigInteger, Column, DateTime, ForeignKey, Index, String, Table, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from xhs_platform.db.catalog_schema import metadata

datasets = Table('display_datasets', metadata,
    Column('id', UUID(as_uuid=True), primary_key=True),
    Column('slot_key', Text, nullable=False, unique=True),
    Column('state', String(24), nullable=False),
    Column('parent_id', UUID(as_uuid=True)),
    Column('cutoff', DateTime(timezone=True), nullable=False),
    Column('published_at', DateTime(timezone=True)),
    Column('calculation_version', Text, nullable=False),
    Column('fingerprint', Text, nullable=False),
    Column('report', JSONB, nullable=False, server_default='{}'),
)
Index('uq_display_published', datasets.c.state, unique=True, postgresql_where=datasets.c.state=='published')
items = Table('display_items', metadata,
    Column('dataset_id', UUID(as_uuid=True), ForeignKey('display_datasets.id'), primary_key=True),
    Column('target_type', String(8), primary_key=True),
    Column('platform_id', Text, primary_key=True),
    Column('payload', JSONB, nullable=False),
)

# Persist the exact existing business projection as native SQL types. Trends stay
# in a separate column so list/count/sort never decompress historical points.
from sqlalchemy import BigInteger,Date,Numeric
from sqlalchemy.sql.sqltypes import NullType
from xhs_platform.web_query.monitor_list import monitor_base
HOT_COLUMNS=[]
from xhs_platform.monitoring.versions import using_version
with using_version('monitor-growth-v2'):
    field_template=monitor_base('goods',True)
    PROJECTION_FIELDS={'goods':tuple(field_template.c.keys()),
                       'shop':tuple(monitor_base('shop',True).c.keys())}
for field in field_template.c:
    if field.name=='platform_id':continue
    col=Column(field.name,Text() if isinstance(field.type,NullType) else field.type)
    items.append_column(col);HOT_COLUMNS.append(col)
for name,type_ in [('seven_day_sales',BigInteger()),('seven_day_precision',Text()),('seven_day_start',Date()),('seven_day_end',Date()),('seven_day_start_sales',BigInteger()),('seven_day_end_sales',BigInteger())]:
    col=Column(name,type_);items.append_column(col);HOT_COLUMNS.append(col)
items.append_column(Column('trend',JSONB,nullable=False,server_default='[]'))
Index('ix_display_sales',items.c.dataset_id,items.c.target_type,items.c.current_sales.desc(),items.c.platform_id)
Index('ix_display_sales_visible',items.c.dataset_id,items.c.target_type,
    items.c.current_sales.desc().nulls_last(),items.c.platform_id,postgresql_include=['monitor_status'])
Index('ix_display_growth',items.c.dataset_id,items.c.target_type,items.c.estimated_24h_growth.desc(),items.c.platform_id)
Index('ix_display_weekly',items.c.dataset_id,items.c.target_type,items.c.seven_day_sales.desc(),items.c.platform_id)

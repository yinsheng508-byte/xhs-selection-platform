"""Shanghai seven-day window; last valid sale on day 7 minus day 1."""

from datetime import timedelta

from sqlalchemy import BigInteger, Date, Text, case, cast, column, func, literal, select
from sqlalchemy.dialects.postgresql import JSONB, distinct_on

from xhs_platform.monitoring.observations import TABLES as OBS
from xhs_platform.monitoring.targets import KEYS
from xhs_platform.monitoring.versions import active_version


def seven_day_sales(conn, kind):
    if conn.info.get('display_dataset'):
        from xhs_platform.display.service import weekly_projection
        return weekly_projection(conn,kind)
    if active_version().startswith('monitor-growth-v3'):
        from xhs_platform.monitoring.schema import growth_metrics
        obs,key=OBS[kind],KEYS[kind]
        latest=select(obs.c.id,obs.c[key],func.row_number().over(partition_by=obs.c[key],
            order_by=[obs.c.producer_observed_at.desc(),obs.c.id.desc()]).label('rn')).where(
            obs.c.origin=='native_monitor',obs.c.fetch_status.in_(('success','partial_success')),
            obs.c.sales_value.is_not(None)).subquery('weekly_anchor')
        week=growth_metrics.c.policy_context['seven_day']
        return select(growth_metrics.c.target_platform_id.label('platform_id'),
            cast(week['value'].astext,BigInteger).label('seven_day_sales'),literal('exact').label('seven_day_precision'),
            cast(func.left(week['start']['observed_at'].astext,10),Date).label('seven_day_start'),
            cast(func.left(week['end']['observed_at'].astext,10),Date).label('seven_day_end'),
            cast(week['start']['sales_value'].astext,BigInteger).label('seven_day_start_sales'),
            cast(week['end']['sales_value'].astext,BigInteger).label('seven_day_end_sales')).join(
                latest,(latest.c.id==growth_metrics.c.current_observation_id) & (latest.c.rn==1)
                & (latest.c[key]==growth_metrics.c.target_platform_id)).where(
                    growth_metrics.c.target_type==kind,growth_metrics.c.calculation_version==active_version(),
                    week['value'].astext.is_not(None)).subquery('seven_day_sales')
    obs, key = OBS[kind], KEYS[kind]
    today = func.date_trunc("day", func.timezone("Asia/Shanghai", func.now())).op("AT TIME ZONE")("Asia/Shanghai")
    first = today - timedelta(days=6)
    day = cast(func.timezone("Asia/Shanghai", obs.c.producer_observed_at), Date)
    daily = (
        select(obs.c[key].label("platform_id"), day.label("day"), obs.c.sales_value,
               obs.c.sales_precision, obs.c.parser_version, obs.c.normalization_version)
        .where(obs.c.fetch_status.in_(("success", "partial_success")),
               obs.c.sales_value.is_not(None), obs.c.sales_value >= 0,
               obs.c.sales_precision.in_(("exact", "approximate")),
               obs.c.producer_observed_at >= first,
               obs.c.producer_observed_at <= func.now(),
               day.in_((cast(func.timezone("Asia/Shanghai", first), Date),
                        cast(func.timezone("Asia/Shanghai", today), Date))))
        .ext(distinct_on(obs.c[key], day))
        .order_by(obs.c[key], day, obs.c.producer_observed_at.desc(), obs.c.id.desc())
        .subquery("seven_daily_sales")
    )
    first_value = func.max(case((daily.c.day == cast(func.timezone("Asia/Shanghai", first), Date), daily.c.sales_value)))
    last_value = func.max(case((daily.c.day == cast(func.timezone("Asia/Shanghai", today), Date), daily.c.sales_value)))
    precision = func.min(daily.c.sales_precision)
    query = (
        select(daily.c.platform_id,
               (last_value - first_value).label("seven_day_sales"),
               precision.label("seven_day_precision"),
               func.min(daily.c.day).label("seven_day_start"),
               func.max(daily.c.day).label("seven_day_end"),
               first_value.label("seven_day_start_sales"),
               last_value.label("seven_day_end_sales"))
        .group_by(daily.c.platform_id)
        .having(func.count() == 2,
                func.min(daily.c.sales_precision) == func.max(daily.c.sales_precision),
                (precision == "exact") | (
                    (func.min(daily.c.parser_version) == func.max(daily.c.parser_version))
                    & (func.min(daily.c.normalization_version) == func.max(daily.c.normalization_version))
                ),
                last_value >= first_value)
    )
    # The retired dual-connection mode keeps monitoring facts in primary.
    # Its typed projection follows visibility's existing JSON bridge.
    from xhs_platform.workbench.visibility import context

    ctx = context(conn)
    if ctx and ctx.get("catalog"):
        import json

        rows = [dict(r) for r in ctx["primary"].execute(query).mappings()]
        return func.jsonb_to_recordset(literal(json.loads(json.dumps(rows, default=str)), type_=JSONB)).table_valued(
            column("platform_id", Text()), column("seven_day_sales", BigInteger()),
            column("seven_day_precision", Text()), column("seven_day_start", Date()),
            column("seven_day_end", Date()), column("seven_day_start_sales", BigInteger()),
            column("seven_day_end_sales", BigInteger()),
        ).render_derived(name="seven_day_sales", with_types=True)
    return query.subquery("seven_day_sales")

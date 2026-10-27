"""Whole visible-goods distributions; zero and unavailable values stay distinct."""

from sqlalchemy import case, func, select

from .visibility import visible_base

BANDS = {
    "sales": (
        "0件",
        [(100, "1–100件"), (500, "100–500件"), (1000, "500–1,000件"), (10000, "1,000–10,000件")],
        "10,000件以上",
    ),
    "price": (
        None,
        [
            (1, "1元以下"),
            (5, "1–5元"),
            (10, "5–10元"),
            (20, "10–20元"),
            (50, "20–50元"),
            (100, "50–100元"),
            (200, "100–200元"),
        ],
        "200元以上",
    ),
    # Compatibility for clients opened before the price chart replaced revenue.
    "revenue": (
        "0元",
        [(100, "100元以下"), (1000, "100–1,000元"), (10000, "1,000–1万元"), (100000, "1万–10万元")],
        "10万元及以上",
    ),
    "growth": (
        "0件/天",
        [
            (10, "1–10件/天"),
            (20, "10–20件/天"),
            (50, "20–50件/天"),
            (100, "50–100件/天"),
            (200, "100–200件/天"),
            (1000, "200–1,000件/天"),
        ],
        "1,000件/天以上",
    ),
}


def goods_distributions(conn):
    b = visible_base(conn, "goods")
    sales = case((b.c.sales_precision.in_(("exact", "approximate")), b.c.current_sales))
    from xhs_platform.monitoring.versions import active_version
    policy=(conn.info.get('display_dataset') or {}).get('calculation_version') or active_version()
    revenue_basis=b.c.estimated_24h_growth if policy.startswith('monitor-growth-v3') else sales
    values = {
        "sales": sales,
        "price": b.c.current_price,
        "revenue": case((b.c.current_price >= 0, revenue_basis * b.c.current_price)),
        "growth": b.c.estimated_24h_growth,
    }
    columns, labels = [], {}
    for metric, value in values.items():
        zero, limits, last = BANDS[metric]
        labels[metric] = (
            ([zero] if zero is not None else [])
            + [label for _, label in limits]
            + [last, "暂无数据"]
        )
        missing = len(labels[metric]) - 1
        offset = int(zero is not None)
        bucket = case(
            (value.is_(None), missing),
            (value < 0, missing),
            *([(value == 0, 0)] if zero is not None else []),
            *[(value < limit, i + offset) for i, (limit, _) in enumerate(limits)],
            else_=missing - 1,
        )
        columns += [
            func.count().filter(bucket == i).label(f"{metric}_{i}")
            for i in range(len(labels[metric]))
        ]
        precision = b.c.input_precision if metric == "growth" else b.c.sales_precision
        columns.append(
            func.count()
            .filter(
                value.is_not(None),
                value >= 0,
                precision == "approximate",
                metric != "price",
            )
            .label(f"{metric}_approximate")
        )
    columns += [
        func.count().filter(b.c.growth_is_fallback).label("growth_fallback_count"),
        func.max(b.c.growth_observed_at).filter(b.c.growth_is_fallback).label("growth_fallback_at"),
    ]
    row = (
        conn.execute(select(*columns).select_from(b).where(b.c.monitor_status != "removed"))
        .mappings()
        .one()
    )
    return {
        metric: {
            "total": sum(row[f"{metric}_{i}"] for i in range(len(names))),
            "approximate_count": row[f"{metric}_approximate"],
            **({"fallback_count": row["growth_fallback_count"],
                "fallback_observed_at": row["growth_fallback_at"]} if metric == "growth" else {}),
            "buckets": [
                {"key": str(i), "label": label, "count": row[f"{metric}_{i}"]}
                for i, label in enumerate(names)
            ],
        }
        for metric, names in labels.items()
    }

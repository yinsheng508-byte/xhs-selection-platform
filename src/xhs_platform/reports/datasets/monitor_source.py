"""Consume the real M05 schema and ranking service; never calculate growth here.

Integration supplies the published C3 version/frozen state. Isolated candidate tests can
inject the immutable producer module, explicitly keeping the resulting package incomplete.
"""

import os

from sqlalchemy import and_, func, or_, select

from xhs_platform.contracts.core import CoreError
from xhs_platform.db.catalog_schema import evidence_files
from xhs_platform.reports.datasets.quality import attach_quality


class ScopedRankingConnection:
    def __init__(self, queries, ids):
        self.queries = queries
        self.ids = ids

    def execute(self, statement):
        # The producer owns ranking eligibility/sort. Restrict its actual SELECT to this
        # selection before execution, rather than downloading or reranking the whole DB.
        if "platform_id" not in statement.selected_columns:
            raise CoreError("INCOMPATIBLE_C3", "validation")
        identity = statement.selected_columns["platform_id"]
        return self.queries.execute(statement.where(identity.in_(self.ids)))


class MonitorAdapter:
    def __init__(self, schema, ranking_service, calculation_version, c3_version, *, frozen=False):
        self.schema = schema
        def frozen_ranking(*args,**kwargs):
            from xhs_platform.monitoring.versions import using_version
            with using_version(calculation_version):return ranking_service(*args,**kwargs)
        self.ranking = frozen_ranking
        self.calculation_version = calculation_version
        self.c3_version = c3_version
        self.frozen = frozen

    def populate(self, data, request, queries, related, cutoff, start, end):
        schema = self.schema
        keys = {"goods": "goods_id", "shop": "seller_id"}
        scopes = {"goods": [r["goods_id"] for r in data["goods"]],
                  "shop": [r["seller_id"] for r in data["shops"]]}
        observed = {}
        metric_map = {}
        target_map = {}
        for kind in ("goods", "shop"):
            key = keys[kind]
            obs = getattr(schema, kind + "_monitor_observations")
            targets = getattr(schema, kind + "_monitor_targets")
            target_rows = related(select(targets).where(targets.c[key].in_(scopes[kind])).order_by(targets.c[key]))
            for row in target_rows:
                row["target_type"] = kind
                data["monitor_targets"].append(row)
                target_map[(kind, row[key])] = row
            rows = related(select(obs).where(obs.c[key].in_(scopes[kind]), obs.c.observed_at >= start,
                obs.c.observed_at < end).order_by(obs.c.observed_at, obs.c.id))
            for row in rows:
                row["target_type"] = kind
                data["monitor_observations"].append(row)
                observed[(kind, row["id"])] = row
            latest = select(obs.c.id.label("observation_id"), obs.c[key].label("platform_id"),
                func.row_number().over(partition_by=obs.c[key], order_by=(obs.c.observed_at.desc(), obs.c.id.desc())).label("position")
            ).where(obs.c[key].in_(scopes[kind]), obs.c.fetch_status.in_(("success", "partial_success")),
                    obs.c.sales_value.is_not(None),(obs.c.origin=='native_monitor' if 'origin' in obs.c else True),obs.c.producer_observed_at<=cutoff).subquery()
            metrics = related(select(schema.growth_metrics).join(latest, and_(
                schema.growth_metrics.c.current_observation_id == latest.c.observation_id,
                schema.growth_metrics.c.target_type == kind
            )).where(latest.c.position == 1,
                     schema.growth_metrics.c.calculation_version == self.calculation_version)
              .order_by(schema.growth_metrics.c.target_platform_id))
            data["growth_metrics"].extend(metrics)
            metric_map.update({(kind, m["target_platform_id"]): m for m in metrics})
            input_ids = {m[field] for m in metrics for field in (
                "previous_observation_id", "current_observation_id") if m[field] is not None}
            section = "goods" if kind == "goods" else "shops"
            projection_keys = {m["key"] for r in data[section] for m in r.get("current_fields_meta", {}).values()
                               if m.get("key")}
            inputs = related(select(obs).where(or_(obs.c.id.in_(sorted(input_ids)),
                obs.c.observation_key.in_(sorted(projection_keys)))).order_by(obs.c.id))
            for row in inputs:
                row["target_type"] = kind
                row["outside_requested_window"] = not start <= row["observed_at"] < end
                row["input_role"] = "metric" if row["id"] in input_ids else "projection"
                data["metric_inputs"].append(row)
                observed[(kind, row["id"])] = row
            if input_ids - {r["id"] for r in inputs}:
                raise CoreError("MISSING_METRIC_INPUT", "validation")
        projection_observations = {r["observation_key"]: r for r in
            data["collection_observations"] + data["projection_inputs"]}
        for row in observed.values():
            projection_observations[row["observation_key"]] = {
                **row, "raw_text_json": {"sales": row["sales_text"], "price": row.get("price_text")}}
        for section, kind, key in (("goods", "goods", "goods_id"), ("shops", "shop", "seller_id")):
            for index, row in enumerate(data[section]):
                row = attach_quality(row, kind, projection_observations)
                metric = metric_map.get((kind, row[key]))
                target = target_map.get((kind, row[key]))
                reason = "not_monitored" if not target else "no_current_metric" if not metric else metric["ineligible_reason"]
                value = metric["estimated_24h_growth"] if metric else None
                row["estimated_24h_growth"] = value
                row["monitor_status"] = target["status"] if target else None
                row["field_quality"]["estimated_24h_growth"] = {
                    "field_status": "missing" if value is None else "present",
                    "precision": metric["input_precision"] if value is not None else "missing",
                    "value_origin": "derived", "missing_reason": reason,
                    "calculation_version": self.calculation_version,
                    "metric_id": metric["id"] if metric else None,
                    "previous_observation_id": metric["previous_observation_id"] if metric else None,
                    "current_observation_id": metric["current_observation_id"] if metric else None,
                }
                if value is None:
                    row["missing_fields"].append("estimated_24h_growth")
                data[section][index] = row
        for name in ("goods-growth", "shop-growth", "low-fan-high-sales"):
            cursor = None
            position = 0
            conn = ScopedRankingConnection(queries, scopes["shop" if name == "shop-growth" else "goods"])
            while True:
                page = self.ranking(conn, name, limit=100, after=cursor)
                for row in page["items"]:
                    position += 1
                    data["rankings"].append({**row, "ranking": name,
                        "position": position, "rank_scope": "selection",
                        "calculation_version": self.calculation_version, "data_cutoff_at": cutoff})
                    if len(data["rankings"]) > request.related_limit:
                        raise CoreError("EXPORT_LIMIT_EXCEEDED", "validation")
                cursor = page["next_cursor"]
                if cursor is None:
                    break
        evidence_ids = {r["evidence_ref"] for r in observed.values() if r.get("evidence_ref")}
        evidence_ids -= {r["id"] for r in data["evidence"]}
        for row in related(select(evidence_files).where(evidence_files.c.id.in_(sorted(evidence_ids))).order_by(evidence_files.c.id)):
            row.update(availability="expired" if row["delete_after"] <= cutoff else "not_checked", hash_verified=False)
            data["evidence"].append(row)
        data["versions"]["C3"] = self.c3_version
        data["versions"]["C3_state"] = "published" if self.frozen else "candidate"
        data["versions"]["calculation"] = self.calculation_version
        data["coverage_gaps"] = [gap for gap in data["coverage_gaps"] if gap != "C3_not_ready"]
        if not self.frozen:
            data["coverage_gaps"].append("C3_candidate_not_published")
        # A published producer version does not freeze this selection as a formal edition.
        data['stage']='candidate';data['dataset_id']=None
        data["export_scope"] = "monitor-candidate"
        data["complete"] = False
        data["coverage_complete"] = not data["coverage_gaps"]
        data["rank_scope"] = {"scope": "selection", "available": True,
            "sort": "official M05 ordering, restricted in SQL", "c3_version": self.c3_version}
        for section in ("monitor_observations", "metric_inputs"):
            times = [r["observed_at"] for r in data[section]]
            data["actual_time_ranges"][section] = {"from": min(times) if times else None,
                                                  "to": max(times) if times else None}


def installed_adapter():
    """Integration sets the actual published version after installing the M05 producer.

    Candidate test environments use a candidate: prefix and can never claim full acceptance.
    No consumer searches or executes another working tree at runtime.
    """
    version = os.environ.get("XHS_DATASET_C3_VERSION", "").strip()
    if not version:
        raise CoreError("DEPENDENCY_NOT_READY", "conflict",
            message="C3 is not configured as published in this environment",
            suggested_action="Use a user file, or let Integration install and configure C3")
    try:
        from xhs_platform.monitoring import rankings, schema
        from xhs_platform.monitoring.versions import active_version
    except ImportError:
        raise CoreError("DEPENDENCY_NOT_READY", "conflict",
                       message="The installed baseline does not include M05 queries") from None
    return MonitorAdapter(schema, rankings.ranking, active_version(), version,
                          frozen=not version.startswith("candidate:"))

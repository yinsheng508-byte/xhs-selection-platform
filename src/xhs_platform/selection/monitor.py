"""Reuse monitor preview/commit, manual task planning and typed rankings."""

from urllib.parse import quote

from xhs_platform.contracts.core import CoreError, digest
from xhs_platform.monitoring.api import CommitRequest, ManualRunRequest, PreviewRequest
from xhs_platform.monitoring.links import parse_link
from xhs_platform.selection.queries import read, selection


def add(service, request, step):
    p = request.params
    if sum(bool(p.get(k)) for k in ("links", "selection_id", "task_id")) > 1:
        raise CoreError("AMBIGUOUS_SCOPE", "validation")
    links = p.get("links")
    if "links" in p and links == []:
        return {"execution_state": "noop", "batches": [], "targets": {"goods": [], "shop": []}}
    reference = p.get("selection_id")
    if not links and not reference and not p.get("task_id"):
        reference = service.context(request).get("selection_id")
    if not links:
        if not reference:
            # Freeze all task members first, rather than silently taking preview's first 500.
            reference = step(
                "scope",
                lambda: read(service, request.model_copy(update={"action": "results"}))[
                    "selection_id"
                ],
            )
        frozen = selection(service, reference)
        if frozen["kind"] not in ("goods", "shop"):
            raise CoreError("NOTES_ARE_REFERENCE_ONLY", "validation")
        prefix = "goods-detail" if frozen["kind"] == "goods" else "shop"
        links = [
            f"https://www.xiaohongshu.com/{prefix}/{quote(i, safe='')}" for i in frozen["members"]
        ]
    if not isinstance(links, list) or len(links) > 10000:
        raise CoreError("MONITOR_SELECTION_LIMIT", "validation")
    links = sorted({parse_link(link).canonical_url for link in links})
    include_shops = p.get("include_shops", False)
    if type(include_shops) is not bool:
        raise CoreError("INVALID_PAYLOAD", "validation")
    outcomes, targets = [], {"goods": set(), "shop": set()}
    for index in range(0, len(links), 500):
        body = PreviewRequest(links=links[index : index + 500]).model_dump(mode="json")
        preview = step(
            f"preview:{index}",
            lambda body=body: service.api("POST", "/api/v1/monitoring/preview", body),
        )
        commit = CommitRequest.model_validate(
            body
            | {
                "preview_digest": preview["preview_digest"],
                "include_shops": include_shops,
                "add_reason": p.get("add_reason"),
            }
        ).model_dump(mode="json")
        if p.get("preview_only"):
            outcomes.append(preview)
            continue
        outcome = step(
            f"commit:{index}",
            lambda commit=commit: service.api("POST", "/api/v1/monitoring/commit", commit),
        )
        outcomes.append(outcome)
        for item in preview["items"]:
            targets[item["kind"]].add(item["platform_id"])
            if include_shops and item.get("seller_id"):
                targets["shop"].add(item["seller_id"])
    frozen_targets = {kind: sorted(ids) for kind, ids in targets.items()}
    if not p.get("preview_only"):
        service.bind(request, monitor_targets=frozen_targets)
    return {
        "execution_state": "previewed"
        if p.get("preview_only")
        else "enrolled"
        if links
        else "noop",
        "batches": outcomes,
        "targets": frozen_targets,
        "note": "只加入名单；更新监控单独创建原Worker任务。首点只能作为基线。",
    }


def update(service, request, step):
    targets = request.params.get("targets")
    if targets is None and request.params.get("use_context"):
        targets = service.context(request).get("monitor_targets")
        if targets is None:
            raise CoreError("MONITOR_TARGETS_REQUIRED", "validation")
    if targets is None:

        def active():
            result = {"goods": [], "shop": []}
            for kind, key in (("goods", "goods_id"), ("shop", "seller_id")):
                after = None
                for _ in range(101):
                    params = {"limit": 100, "status": "active"}
                    if after:
                        params["after_id"] = after
                    page = service.api("GET", "/api/v1/monitoring/targets/" + kind, params=params)
                    result[kind].extend(row[key] for row in page["items"])
                    if len(result[kind]) > 10000:
                        raise CoreError("MONITOR_SELECTION_LIMIT", "validation")
                    after = page["next_id"]
                    if not after:
                        break
            return result

        targets = step("active_targets", active)
    if not isinstance(targets, dict) or set(targets) - {"goods", "shop"}:
        raise CoreError("INVALID_MONITOR_TARGETS", "validation")
    bodies = []
    for kind in ("goods", "shop"):
        ids = targets.get(kind, [])
        if not isinstance(ids, list):
            raise CoreError("INVALID_MONITOR_TARGETS", "validation")
        if len(ids) > 10000:
            raise CoreError("MONITOR_SELECTION_LIMIT", "validation")
        for offset in range(0, len(ids), 5000):
            bodies.append(
                ManualRunRequest(
                    kind=kind,
                    target_ids=ids[offset : offset + 5000],
                    idempotency_key="selection:" + digest([request.request_id, kind, offset]),
                ).model_dump(mode="json")
            )
    runs = []
    for body in bodies:
        runs.append(
            step(
                body["idempotency_key"],
                lambda body=body: service.api(
                    "POST", "/api/v1/monitoring/runs:create-manual", body
                ),
            )
        )
    return {
        "execution_state": "queued" if any(r.get("task_id") for r in runs) else "noop",
        "runs": runs,
        "note": "建单不等于观测完成；冷却和不可用对象沿用原Worker规则。",
    }


def rankings(service, request):
    p = request.params
    name = p.get("name", "goods-growth")
    if name not in ("goods-growth", "shop-growth", "low-fan-high-sales"):
        raise CoreError("INVALID_RANKING", "validation")
    filters = {"limit": 20} | p.get("filters", {})
    if set(filters) - {"limit", "after"}:
        raise CoreError("INVALID_RANKING_FILTER", "validation")
    return service.api("GET", "/api/v1/rankings/" + name, params=filters)

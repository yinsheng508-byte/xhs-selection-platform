"""Adapt references into the existing A02/A03 workflow; AI still writes the reports."""

import os
from pathlib import Path

from xhs_platform.contracts.core import CoreError
from xhs_platform.db.connection import make_engine
from xhs_platform.reports.datasets.monitor_source import installed_adapter
from xhs_platform.reports.runs.contracts import RunRequest
from xhs_platform.reports.runs.guide import write_guide
from xhs_platform.reports.runs.snapshot import prepare
from xhs_platform.selection.queries import selection
from xhs_platform.selection.service import ROOT


def report(service, request, step):
    params = dict(request.params)
    task_id = params.pop("task_id", None)
    reference = params.pop("selection_id", None)
    if task_id and reference:
        raise CoreError("AMBIGUOUS_SCOPE", "validation")
    if (task_id or reference) and (
        params.get("export") or params.get("packages") or params.get("all_library")
    ):
        raise CoreError("AMBIGUOUS_SCOPE", "validation")
    explicit = (
        task_id
        or reference
        or params.get("export")
        or params.get("packages")
        or params.get("all_library")
        or params.get("products")
        or params.get("candidate_file")
    )
    if not explicit and request.action != "research":
        context = service.context(request)
        reference = context.get("selection_id")
        if not reference and len(context.get("task_ids", [])) == 1:
            task_id = context["task_ids"][0]
    export = dict(params.get("export", {}))
    if task_id:
        # Verify source type rather than silently scoring a notes-only task as goods.
        task = service.api("GET", "/api/v1/tasks/" + str(task_id))
        if request.action == "survey" and task.get("task_type") == "collect_notes":
            raise CoreError("NOTES_ARE_REFERENCE_ONLY", "validation")
        export["task_id"] = task_id
    if reference:
        frozen = selection(service, reference)
        if frozen["kind"] != "goods":
            raise CoreError("GOODS_SELECTION_REQUIRED", "validation")
        if not frozen["members"] or len(frozen["members"]) > 1000:
            raise CoreError("REPORT_SELECTION_SIZE", "validation")
        export["goods_ids"] = frozen["members"]
        if len(frozen["scope"].get("task_ids") or []) == 1:
            export["task_id"] = frozen["scope"]["task_ids"][0]
    if export:
        params["export"] = export
    title = params.get("title")
    if not title:
        raise CoreError("REPORT_TITLE_REQUIRED", "validation")
    if request.action == "research" and not export and not params.get("packages"):
        RunRequest.model_validate(params | {"kind": "research"})
        # Keep independent online research usable without a PG connection.
        return {
            "execution_state": "ai_work_required",
            "mode": "independent_online",
            "title": title,
            "references": [
                str(ROOT / "skills/xuan-pin/package/references" / name)
                for name in ("xuan-pin-research.md", "xuan-pin-research-sources.md")
            ],
            "next_action": "读取原研究规范，实际联网研究并按原五章保存报告；不要声称CLI已完成研究。",
        }
    catalog_only = (
        not os.environ.get("XHS_DATASET_C3_VERSION")
        and not params.get("packages")
        and not export.get("input_file")
    )
    if catalog_only:
        params["export"] = export | {"mode": "catalog-only"}
    req = RunRequest.model_validate(params | {"kind": request.action})
    root = Path(os.environ.get("XHS_REPORT_ROOT", ROOT / "data/reports")).resolve()

    def snapshot():
        engine = None
        try:
            settings = service.configuration()
            if not req.packages and not req.export.get("input_file"):
                engine = make_engine(settings)
            return str(
                prepare(
                    req,
                    root,
                    engine=engine,
                    expected_database=settings.expected_database,
                    monitor=installed_adapter() if engine and not catalog_only else None,
                )
            )
        finally:
            if engine is not None:
                engine.dispose()

    run = Path(step("report_prepare", snapshot))
    guide = write_guide(run)
    service.bind(request, report_run_id=run.name, report_root=str(root))
    return {
        "run_id": run.name,
        "path": str(run),
        "guide": str(guide),
        "report_root": str(root),
        "execution_state": "ai_work_required",
        "coverage": "catalog-only; C3_not_ready" if catalog_only else "see input manifest",
        "next_action": "读取guide并按原流程生成/保存；survey可先调用reports runs survey；analysis逐品save-product后merge；finalize登记，失败仅补登记。",
    }

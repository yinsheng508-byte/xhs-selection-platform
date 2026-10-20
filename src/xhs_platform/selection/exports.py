"""Small CSV/JSON exports of the exact frozen member set."""

import csv
import hashlib
import io
import json
import os
from datetime import UTC, datetime

from xhs_platform.contracts.core import CoreError
from xhs_platform.reports.datasets.package import serializable
from xhs_platform.selection.queries import connection, read, selected_rows, selection


def export(service, request, step):
    p = request.params
    fmt = p.get("format", "csv")
    if fmt not in ("csv", "json"):
        raise CoreError("INVALID_EXPORT_FORMAT", "validation")
    explicit = p.get("selection_id")
    if explicit and (p.get("task_id") or p.get("task_ids") or p.get("campaign_id")):
        raise CoreError("AMBIGUOUS_SCOPE", "validation")
    reference = explicit or (
        None
        if p.get("task_id") or p.get("task_ids") or p.get("campaign_id")
        else service.context(request).get("selection_id")
    )
    if not reference:
        if not (p.get("task_id") or p.get("task_ids") or p.get("campaign_id") or service.context(request).get("task_ids")):
            raise CoreError("EXPORT_SCOPE_REQUIRED", "validation")
        reference = step(
            "selection",
            lambda: read(service, request.model_copy(update={"action": "results",
                "params": p | ({"view": "data", "kind": "goods"} if p.get("campaign_id") else {})}))["selection_id"],
        )
    value = selection(service, reference)
    if p.get("kind") and p["kind"] != value["kind"]:
        raise CoreError("SELECTION_KIND_MISMATCH", "validation")
    with connection(service.configuration()) as conn:
        rows = serializable(selected_rows(service, conn, value))
    if fmt == "json":
        data = json.dumps(rows, ensure_ascii=False, indent=2).encode("utf-8")
    else:
        flat_rows = []
        for row in rows:
            flat = {
                k: v
                for k, v in row.items()
                if k not in ("fields", "raw_text", "precision", "field_status")
            }
            flat.update(row.get("fields", {}))
            for group, prefix in (
                ("raw_text", "raw_"),
                ("precision", "precision_"),
                ("field_status", "status_"),
            ):
                flat.update({prefix + key: value for key, value in row.get(group, {}).items()})
            detail = flat.get("note_detail")
            if isinstance(detail, dict):
                flat.update(
                    {
                        key: detail.get(key)
                        for key in (
                            "body_text",
                            "body_completeness",
                            "topics",
                            "media",
                            "source_observed_at",
                            "detail_verified_at",
                        )
                    }
                )
            flat_rows.append(flat)
        fields = sorted({key for row in flat_rows for key in row}) or ["platform_id"]
        output = io.StringIO(newline="")
        writer = csv.DictWriter(output, fieldnames=fields)
        writer.writeheader()
        for row in flat_rows:
            values = {}
            for key in fields:
                cell = row.get(key)
                if isinstance(cell, (dict, list)):
                    cell = json.dumps(cell, ensure_ascii=False)
                # Keep JSON lossless; prefix dangerous spreadsheet cells only in CSV.
                if isinstance(cell, str) and cell.lstrip().startswith(
                    ("=", "+", "-", "@", "\t", "\r")
                ):
                    cell = "'" + cell
                values[key] = cell
            writer.writerow(values)
        data = b"\xef\xbb\xbf" + output.getvalue().encode("utf-8")
    target = service.state.path("exports", request.request_id).with_suffix("." + fmt)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = target.with_suffix(".tmp")
    temp.write_bytes(data)
    os.chmod(temp, 0o600)
    os.replace(temp, target)
    manifest = {
        "selection_id": reference,
        "kind": value["kind"],
        "scope": value["scope"],
        "members": value["members"],
        "row_count": len(rows),
        "format": fmt,
        "sha256": hashlib.sha256(data).hexdigest(),
        "path": str(target),
        "exported_at": datetime.now(UTC).isoformat(),
        "value_scope": "task_observations_only"
        if value["scope"].get("task_ids") and value["scope"].get("value_mode") != "catalog"
        else "current_catalog_at_read_time",
        "csv_formula_protection": fmt == "csv",
        "csv_text_import": "ID及数值列按文本导入Excel；CSV本身没有单元格类型"
        if fmt == "csv"
        else None,
        "manifest_path": str(service.state.path("export_manifests", request.request_id)),
    }
    service.state.write("export_manifests", request.request_id, manifest)
    service.bind(request, selection_id=reference, export_path=str(target))
    return manifest

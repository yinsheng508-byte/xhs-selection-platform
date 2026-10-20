"""Read user-supplied Excel candidates without migrating them into platform facts."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from xhs_platform.contracts.core import CoreError, count, money, normalize_keyword
from xhs_platform.reports.datasets import SCHEMA_VERSION
from xhs_platform.reports.datasets.models import ExportRequest, empty_sections
from xhs_platform.reports.datasets.package import sha
from xhs_platform.reports.datasets.reader import source_sha

ALIASES = {
    "goods_id": ("商品ID", "goods_id"), "title": ("商品标题", "商品名称"),
    "sales": ("销量", "商品销量"), "price": ("价格（元）", "商品价格"),
    "goods_url": ("商品链接", "goods_url"), "keyword": ("检索词", "来源关键词"),
    "batch_id": ("来源批次", "batch_id"), "observed_at": ("采集时间", "观测时间"),
    "seller_id": ("店铺ID", "seller_id"), "fans": ("店铺粉丝数",),
    "review_count": ("好评人数",), "sales_last_3_months": ("近3个月销量",),
}


def load_workbook(path):
    try:
        from openpyxl import load_workbook as open_book
    except ImportError:
        raise CoreError("XLSX_DEPENDENCY_MISSING", "technical",
            suggested_action="Install requirements-datasets.txt in this environment") from None
    return open_book(path, read_only=True, data_only=False, keep_links=False)


def timestamp(value):
    if value is None:
        return None
    if not isinstance(value, datetime):
        value = datetime.fromisoformat(str(value).strip())
    if value.tzinfo is None:
        value = value.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
    return value.astimezone(UTC)


def headers(row):
    cells = {str(c.value).strip(): i for i, c in enumerate(row) if c.value is not None}
    return {field: cells[a] for field, aliases in ALIASES.items() for a in aliases if a in cells}


def read_file(request: ExportRequest):
    from xhs_platform.reports.runs.contracts import skill_identity
    path = request.input_file.expanduser().resolve()
    if path.suffix.lower() != ".xlsx" or not path.is_file():
        raise CoreError("INVALID_SOURCE_FILE", "validation")
    if path.stat().st_size > request.max_bytes:
        raise CoreError("EXPORT_LIMIT_EXCEEDED", "validation")
    if request.as_of or request.task_id:
        raise CoreError("UNSUPPORTED_FILE_FILTER", "validation",
            suggested_action="File batch IDs are not platform task IDs; use batch-id")
    original_hash = sha(path.read_bytes())
    workbook = load_workbook(path)
    from openpyxl.cell.read_only import EmptyCell
    from openpyxl.utils import get_column_letter
    try:
        sheets = [workbook[request.sheet]] if request.sheet in workbook.sheetnames else (
            list(workbook) if request.sheet is None else [])
        choices = []
        for sheet in sheets:
            for row in sheet.iter_rows(max_row=50):
                mapping = headers(row)
                if {"goods_id", "title"} <= mapping.keys():
                    choices.append((sheet, row[0].row, mapping, [c.value for c in row]))
                    break
        if len(choices) != 1:
            raise CoreError("XLSX_HEADER_AMBIGUOUS", "validation",
                suggested_action="Specify one sheet with goods_id and product title headers")
        sheet, header_row, mapping, source_headers = choices[0]
        if sheet.max_row is not None and sheet.max_row > 100000:
            raise CoreError("EXPORT_LIMIT_EXCEEDED", "validation")
        notes = [[c.value for c in row] for row in sheet.iter_rows(max_row=header_row - 1)]
        records = []
        for row_number, cells in enumerate(sheet.iter_rows(min_row=header_row + 1), header_row + 1):
            if not any(c.value is not None for c in cells):
                continue
            if len(records) >= 100000:
                raise CoreError("EXPORT_LIMIT_EXCEEDED", "validation")
            values = {}
            locators = {}
            for field, index in mapping.items():
                cell = cells[index] if index < len(cells) else EmptyCell()
                if cell.data_type == "f":
                    raise CoreError("FORMULA_SOURCE_UNSUPPORTED", "validation",
                        message="Formula cells require an explicit evaluated source")
                if cell.data_type == "e":
                    raise CoreError("INVALID_SOURCE_CELL", "validation")
                value = cell.value
                if value == "":
                    value = None
                if field in ("sales", "fans", "review_count", "sales_last_3_months") and value is not None:
                    if isinstance(value, float):
                        if not value.is_integer():
                            raise CoreError("INVALID_SOURCE_CELL", "validation")
                        value = int(value)
                    value = str(count(value))
                elif field == "price" and value is not None:
                    value = str(money(str(value)))
                elif field == "observed_at":
                    value = timestamp(value)
                elif value is not None:
                    value = str(value).strip()
                values[field] = value
                locators[field] = f"{get_column_letter(index + 1)}{row_number}"
            if not values.get("goods_id"):
                raise CoreError("MISSING_SOURCE_IDENTITY", "validation")
            values["_source_cells"] = {
                f"{get_column_letter(index + 1)}{row_number}": {
                    "value": cell.value.isoformat() if isinstance(cell.value, datetime) else cell.value,
                    "type": cell.data_type,
                } for index, cell in enumerate(cells)
            }
            records.append((row_number, values, locators))
    finally:
        workbook.close()
    if sha(path.read_bytes()) != original_hash:
        raise CoreError("SOURCE_FILE_CHANGED", "conflict")
    ids = [v["goods_id"] for _, v, _ in records]
    if len(set(ids)) != len(ids):
        raise CoreError("DUPLICATE_SOURCE_IDENTITY", "validation",
            suggested_action="Resolve duplicate goods IDs explicitly; titles are not identities")
    times = [v.get("observed_at") for _, v, _ in records if v.get("observed_at")]
    # No file mtime or today's date is invented as the original observation time.
    cutoff = max(times) if times else None
    history_end = request.history_to or (cutoff + timedelta(microseconds=1) if cutoff else None)
    history_start = request.history_from or (
        history_end - timedelta(days=request.history_days) if history_end else None)
    if history_start and history_end and history_start >= history_end:
        raise CoreError("INVALID_TIME_RANGE", "validation")
    selected = []
    for row, v, locators in records:
        if (request.goods_ids or request.seller_ids) and (
                v["goods_id"] not in request.goods_ids and v.get("seller_id") not in request.seller_ids):
            continue
        if request.keyword and (not v.get("keyword") or
                normalize_keyword(v["keyword"]) != normalize_keyword(request.keyword)):
            continue
        if request.title_contains and request.title_contains.casefold() not in (v.get("title") or "").casefold():
            continue
        if request.batch_id and v.get("batch_id") != request.batch_id:
            continue
        if request.sales_min is not None and (v.get("sales") is None or int(v["sales"]) < request.sales_min):
            continue
        if request.price_max is not None and (v.get("price") is None or Decimal(v["price"]) > request.price_max):
            continue
        at = v.get("observed_at")
        if request.discovered_from and (not at or at < request.discovered_from):
            continue
        if request.discovered_to and (not at or at >= request.discovered_to):
            continue
        selected.append((row, v, locators))
    selected.sort(key=lambda record: record[1]["goods_id"])
    truncated = len(selected) > request.limit
    if truncated and not request.allow_partial:
        raise CoreError("EXPORT_LIMIT_EXCEEDED", "validation")
    selected = selected[:request.limit]
    bundle = empty_sections()
    observations = []
    for row, v, locators in selected:
        observation_key = f"xlsx:{original_hash}:{sheet.title}:{row}"
        quality = {}
        for field in ("title", "goods_url", "seller_id", "price", "sales", "review_count",
                      "sales_last_3_months", "fans"):
            value = v.get(field)
            numeric = field in ("price", "sales", "review_count", "sales_last_3_months", "fans")
            quality[field] = {
                "field_status": "missing" if value is None else "present",
                "precision": ("exact" if value is not None else "missing") if numeric else None,
                "precision_scope": "file_cell_not_platform_verified",
                "missing_reason": "not_in_source_file" if value is None else None,
                "value_origin": "fact", "observation_key": observation_key,
                "observed_at": v.get("observed_at"), "extract_source": "user_xlsx",
                "source_ref": original_hash, "source_sheet": sheet.title,
                "source_cell": locators.get(field), "parser_version": "xlsx-candidates-v1",
                "normalization_version": "file-values-v1",
                "raw_text": None if value is None else str(value),
                "evidence_ref": original_hash,
            }
        goods = {"goods_id": v["goods_id"], "title": v.get("title"), "goods_url": v.get("goods_url"),
                 "seller_id": v.get("seller_id"), "current_price": v.get("price"),
                 "current_sales": v.get("sales"), "review_count": v.get("review_count"),
                 "sales_last_3_months": v.get("sales_last_3_months"), "current_fans": v.get("fans"),
                 "status": "external_candidate", "qualification_status": "not_evaluated_file",
                 "first_seen_at": v.get("observed_at"), "last_seen_at": v.get("observed_at"),
                 "field_quality": quality, "missing_fields": [k for k, q in quality.items()
                                                               if q["field_status"] == "missing"]}
        bundle["goods"].append(goods)
        bundle["source_hits"].append({"hit_key": observation_key, "entity_type": "goods",
            "entity_platform_id": v["goods_id"], "source_type": "user_file",
            "source_ref": original_hash, "source_sheet": sheet.title, "source_row": str(row),
            "keyword": v.get("keyword"), "batch_id": v.get("batch_id"), "hit_at": v.get("observed_at")})
        observations.append({"observation_key": observation_key, "goods_id": v["goods_id"],
            "source_sheet": sheet.title, "source_row": str(row), "observed_at": v.get("observed_at"),
            "fields": {k: value for k, value in v.items() if k != "_source_cells"},
            "source_cells": v["_source_cells"], "cell_refs": locators,
            "precision_scope": "file_cell_not_platform_verified"})
    bundle["external_observations"] = [o for o in observations if not o["observed_at"] or
        (history_start <= o["observed_at"] < history_end)]
    bundle["external_projection_inputs"] = [o for o in observations
        if o not in bundle["external_observations"]]
    for observation in bundle["external_projection_inputs"]:
        observation["outside_requested_window"] = True
    keywords_found = sorted({v.get("keyword") for _, v, _ in selected if v.get("keyword")})
    bundle["keywords"] = [{"text": k, "normalized_text": normalize_keyword(k),
                            "source_type": "user_file", "source_ref": original_hash} for k in keywords_found]
    selected_ids = {g["goods_id"] for g in bundle["goods"]}
    actual_ranges = {}
    for section in ("external_observations", "external_projection_inputs", "source_hits"):
        at = [r.get("observed_at", r.get("hit_at")) for r in bundle[section]]
        at = [value for value in at if value is not None]
        actual_ranges[section] = {"from": min(at) if at else None, "to": max(at) if at else None}
    source = {"name": path.name, "path": str(path), "sha256": original_hash,
        "sheet": sheet.title, "header_row": header_row, "source_rows": len(records), "source_headers": source_headers,
        "notes": notes, "timezone_assumption": "Naive source timestamps interpreted as Asia/Shanghai",
        "precision_scope": "file_cell_not_platform_verified", "parser_version": "xlsx-candidates-v1"}
    bundle["evidence"] = [{"id": original_hash, "kind": "user_xlsx", "source_name": path.name,
                           "sha256": original_hash, "availability": "available", "hash_verified": True}]
    bundle.update(data_cutoff_at=cutoff, data_origin="user_xlsx", source_file=source,
        export_scope="user-file", requested_time_range={"from": history_start, "to": history_end},
        actual_time_ranges=actual_ranges,
        filters=request.model_dump(mode="json"), versions={"C1": "1.0", "C2": "1.0", "C3": None,
            "C4": SCHEMA_VERSION, "skill": skill_identity()["version"], "query": "file-candidates-v1",
            "source_sha": source_sha()}, coverage_gaps=["shop_identity_not_in_file",
            "monitor_history_not_in_file", "growth_not_in_file", "rankings_not_in_file",
            "platform_precision_unverified"], coverage_complete=False,
        rank_scope={"scope": "selection", "available": False, "reason": "no_monitor_history"},
        complete=not truncated, truncated=truncated,
        unmatched={"goods_ids": sorted(set(request.goods_ids) - set(ids)),
                   "seller_ids": sorted(set(request.seller_ids) - {
                       v.get("seller_id") for _, v, _ in records if v.get("seller_id")})},
        not_exported={"goods_ids": sorted(set(request.goods_ids) & set(ids) - selected_ids),
                      "reason": "truncated_or_filtered_selection"},
        query_sql="-- User XLSX source. No SQL or database migration applies.\n",
        query_params={"input_file": str(path), "sheet": sheet.title, "sha256": original_hash,
                      "request": request.model_dump(mode="json")})
    return bundle

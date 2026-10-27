import csv
import hashlib
import io
import json
import os
import shutil
import tempfile
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from xhs_platform.contracts.core import CoreError
from xhs_platform.reports.datasets import SCHEMA_VERSION
from xhs_platform.reports.datasets.models import SECTIONS, ExportRequest

SURVEY_COLUMNS = (
    "商品名称", "商品价格", "商品销量", "好评人数", "近3个月销量", "店铺粉丝数",
    "goods_id", "seller_id", "累计销量精度", "销量观测时间", "店铺粉丝精度",
    "店铺粉丝观测时间", "24小时预估日增", "数据质量引用",
    "店铺粉丝缺失原因", "日增缺失原因", "销量精度范围",
)
QUALITY_COLUMNS = (
    "entity_type", "entity_id", "field", "value", "field_status", "precision",
    "missing_reason", "value_origin", "observation_key", "observed_at", "extract_source",
    "source_ref", "parser_version", "normalization_version", "raw_text", "evidence_ref",
    "source_hit_keys", "source_resolution", "source_sheet", "source_cell", "precision_scope",
)


def serializable(value):
    if isinstance(value, dict):
        return {k: serializable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [serializable(v) for v in value]
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value,date):
        return value.isoformat()
    if isinstance(value, (Decimal, UUID)):
        return str(value)
    # DB quantities/identities remain lossless text; manifest counts are written separately.
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return value


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def csv_bytes(columns, rows):
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    writer.writerows({k: json.dumps(v, ensure_ascii=False, sort_keys=True)
                     if isinstance(v, (list, dict)) else v for k, v in row.items()} for row in rows)
    return stream.getvalue().encode("utf-8")


def survey_rows(data):
    shops = {s["seller_id"]: s for s in data["shops"]}
    for goods in data["goods"]:
        shop = shops.get(goods.get("seller_id"), {})
        q = goods.get("field_quality", {})
        sq = shop.get("field_quality", {})
        fq = sq.get("fans", {}) if shop else q.get("fans", {})
        fans = shop.get("current_fans") if shop else goods.get("current_fans")
        yield {
            "商品名称": goods.get("title"), "商品价格": goods.get("current_price"),
            "商品销量": goods.get("current_sales"), "好评人数": goods.get("review_count"),
            "近3个月销量": goods.get("sales_last_3_months"),
            "店铺粉丝数": fans, "goods_id": goods["goods_id"],
            "seller_id": goods.get("seller_id"),
            "累计销量精度": q.get("sales", {}).get("precision"),
            "销量观测时间": q.get("sales", {}).get("observed_at"),
            "店铺粉丝精度": fq.get("precision"),
            "店铺粉丝观测时间": fq.get("observed_at"),
            "24小时预估日增": goods.get("estimated_24h_growth"),
            "数据质量引用": "goods:" + goods["goods_id"],
            "店铺粉丝缺失原因": (fq.get("missing_reason") if fq else
                "seller_id_missing" if not goods.get("seller_id") else "shop_not_available"),
            "日增缺失原因": q.get("estimated_24h_growth", {}).get("missing_reason",
                "no_monitor_history" if data["data_origin"] == "user_xlsx" else "C3_not_ready"),
            "销量精度范围": q.get("sales", {}).get("precision_scope", "platform_observation"),
        }


def quality_rows(data):
    for section, kind, id_key, value_keys in (
        ("goods", "goods", "goods_id", {"price": "current_price", "sales": "current_sales", "fans": "current_fans"}),
        ("shops", "shop", "seller_id", {"sales": "current_sales", "fans": "current_fans"}),
        ("notes", "note", "note_id", {}),
    ):
        for row in data[section]:
            for field, quality in sorted(row.get("field_quality", {}).items()):
                yield {"entity_type": kind, "entity_id": row[id_key], "field": field,
                       "value": row.get(value_keys.get(field, field)), **quality}


def md_text(value):
    return str(value or "").replace("&", "&amp;").replace("<", "&lt;").replace(
        ">", "&gt;"
    ).replace("|", "\\|").replace("\n", "<br>").replace("\r", "")


def context_md(data, quality_stats):
    cutoff = datetime.fromisoformat(data["data_cutoff_at"]).astimezone(
        ZoneInfo("Asia/Shanghai")).isoformat() if data["data_cutoff_at"] else "未提供观测时间"
    lines = [f"# {data['dataset_type']} 数据说明", "",
             f"数据截止：{cutoff}（Asia/Shanghai）；来源：{data['data_origin']}。",
             f"导出范围完整性：{data['complete']}；主商品：{len(data['goods'])}；店铺：{len(data['shops'])}；独立笔记：{len(data['notes'])}。",
             f"覆盖缺口：{md_text(', '.join(data['coverage_gaps']))}。",
             "", "[完整数据](dataset.json) · [字段质量](field-quality.csv) · [manifest](manifest.json)",
             "", "这是数据阅读入口。缺失不是0；24小时预估日增是推导指标，非平台今日销量。",
             "同关键词笔记若被纳入，只作独立内容观察；不推断与商品有关联，也不进入商品评分。",
             "好评人数、近3个月销量及粉丝等字段仅在源数据实际提供时保留；不替代Skill评分或联网研究。",
             "", "## 质量统计", "", "```json", json.dumps(quality_stats, ensure_ascii=False,
                                                                      sort_keys=True, indent=2),
             "```", "", "## 商品预览（最多20条，完整行见JSON/CSV）", "",
             "| goods_id | 商品名称 | 累计销量 | 精度 |", "|---|---|---|---|"]
    if data.get("source_file"):
        source = data["source_file"]
        lines[6:6] = [f"原文件：{md_text(source['name'])}；工作表：{md_text(source['sheet'])}；表头行：{source['header_row']}；原始商品行：{source['source_rows']}。",
                      f"文件SHA256：{source['sha256']}。",
                      "精确度只指文件单元格，不代表已核验平台精确值。源文件没有监控历史，日增和三榜留空。",
                      "文件行范围已全部导出，也不代表所有业务字段齐全。"]
    for row in data["goods"][:20]:
        lines.append("| " + " | ".join(md_text(v) for v in (
            row["goods_id"], row.get("title"), row.get("current_sales"),
            row.get("field_quality", {}).get("sales", {}).get("precision"),
        )) + " |")
    if data["unmatched"]:
        lines.extend(["", "未命中身份：", "```json", json.dumps(data["unmatched"],
                                                   ensure_ascii=False, sort_keys=True), "```"])
    if data.get("not_exported", {}).get("goods_ids"):
        lines.extend(["", "身份存在但被筛选/上限排除：", "```json",
                      json.dumps(data["not_exported"], ensure_ascii=False, sort_keys=True), "```"])
    return ("\n".join(lines) + "\n").encode()


def quality_summary(data):
    counts = {}
    for row in quality_rows(data):
        key = row["entity_type"] + "." + row["field"]
        item = counts.setdefault(key, {"missing": 0, "exact": 0, "approximate": 0,
                                      "provenance_unresolved": 0})
        if row.get("field_status") == "missing":
            item["missing"] += 1
        elif row.get("precision") in ("exact", "approximate"):
            item[row["precision"]] += 1
        if row.get("missing_reason") == "provenance_unresolved":
            item["provenance_unresolved"] += 1
    return counts


def write_package(bundle, request: ExportRequest, output_root: Path):
    data = serializable(bundle)
    if set(SECTIONS) - data.keys():
        raise CoreError("INVALID_DATASET", "validation")
    data.update(schema_version=SCHEMA_VERSION, dataset_type=request.dataset_type)
    data["versions"]["C4"] = SCHEMA_VERSION
    for section, key in (("goods", "goods_id"), ("shops", "seller_id"), ("notes", "note_id")):
        rows = data[section]
        if len({r[key] for r in rows}) != len(rows):
            raise CoreError("DUPLICATE_DATASET_IDENTITY", "validation")
    if len(data["goods"]) > request.limit:
        raise CoreError("EXPORT_LIMIT_EXCEEDED", "validation")
    related = sum(len(data[s]) for s in SECTIONS if s != "goods")
    if related > request.related_limit:
        raise CoreError("EXPORT_LIMIT_EXCEEDED", "validation")
    stats = quality_summary(data)
    dataset_bytes = json_bytes(data)
    files = {
        "dataset.json": (dataset_bytes, len(data["goods"])),
        "field-quality.csv": (csv_bytes(QUALITY_COLUMNS, quality_rows(data)),
                              sum(len(r.get("field_quality", {})) for s in ("goods", "shops", "notes")
                                  for r in data[s])),
        "context.md": (context_md(data, stats), min(20, len(data["goods"]))),
        "query.sql": (data["query_sql"].encode(), None),
        "query-params.json": (json_bytes(data["query_params"]), None),
    }
    if request.dataset_type == "survey-candidates" or request.format == "csv":
        files["survey.csv"] = (csv_bytes(SURVEY_COLUMNS, survey_rows(data)), len(data["goods"]))
    now = datetime.now(UTC)
    export_id = uuid4().hex
    manifest = {
        "schema_version": SCHEMA_VERSION, "dataset_type": request.dataset_type,
        "export_id": export_id, "generated_at": now.isoformat(),
        "data_cutoff_at": data["data_cutoff_at"], "timezone": "Asia/Shanghai",
        "requested_time_range": data["requested_time_range"],
        "actual_time_ranges": data["actual_time_ranges"], "filters": data["filters"],
        "query_ref": "query.sql", "query_hash": sha(files["query.sql"][0]),
        "versions": data["versions"], "data_origin": data["data_origin"],
        "row_count": len(data["goods"]), "counts_by_section": {s: len(data[s]) for s in SECTIONS},
        "quality": stats, "coverage_gaps": data["coverage_gaps"],
        "rank_scope": data["rank_scope"], "limits": {"goods": request.limit,
            "related": request.related_limit, "bytes": request.max_bytes},
        "truncated": data["truncated"], "complete": data["complete"],
        "content_sha256": sha(dataset_bytes),
        "reproducibility": {"frozen_export": "verify content_sha256 and file hashes",
                            "live_query": "same SQL may change as database changes"},
        "files": [{"path": name, "format": name.rsplit(".", 1)[-1], "rows": count,
                   "bytes": len(content), "sha256": sha(content)}
                  for name, (content, count) in sorted(files.items())],
    }
    manifest.update(export_scope=data.get("export_scope", "catalog-diagnostic"),
                    stage=data.get('stage','candidate'),dataset_id=data.get('dataset_id'),
                    coverage_complete=data.get("coverage_complete", not data["coverage_gaps"]),
                    source_file=data.get("source_file"))
    manifest_bytes = json_bytes(manifest)
    if sum(len(content) for content, _ in files.values()) + len(manifest_bytes) > request.max_bytes:
        raise CoreError("EXPORT_LIMIT_EXCEEDED", "validation")
    parent = output_root.expanduser().resolve() / now.astimezone(
        ZoneInfo("Asia/Shanghai")
    ).strftime("%Y-%m-%d")
    parent.mkdir(parents=True, exist_ok=True)
    final = parent / f"{request.dataset_type}-{export_id}"
    temporary = Path(tempfile.mkdtemp(prefix=".pending-", dir=parent))
    try:
        for name, (content, _) in files.items():
            (temporary / name).write_bytes(content)
        (temporary / "manifest.json").write_bytes(manifest_bytes)
        verify_package(temporary)
        os.rename(temporary, final)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return {"status": "ok" if data["complete"] else "partial", "path": str(final),
            "manifest": str(final / "manifest.json"), "export_id": export_id,
            "row_count": len(data["goods"]), "complete": data["complete"],
            "truncated": data["truncated"], "content_sha256": manifest["content_sha256"],
            "coverage_gaps": data["coverage_gaps"]}


def verify_package(root: Path):
    """Verify local frozen export; never execute its SQL or instructions."""
    try:
        root = root.resolve()
        if (root / "manifest.json").is_symlink():
            raise ValueError
        manifest = json.loads((root / "manifest.json").read_bytes())
        names = {"manifest.json"}
        for file in manifest["files"]:
            name = file["path"]
            if name in names or Path(name).name != name or name in (".", ".."):
                raise ValueError
            names.add(name)
            path = root / name
            if path.is_symlink() or not path.is_file():
                raise ValueError
            content = path.read_bytes()
            if len(content) != file["bytes"] or sha(content) != file["sha256"]:
                raise ValueError
        if {p.name for p in root.iterdir()} != names:
            raise ValueError
        required = {"manifest.json", "dataset.json", "context.md", "field-quality.csv",
                    "query.sql", "query-params.json"}
        if not required <= names or names - required - {"survey.csv"}:
            raise ValueError
        data_bytes = (root / "dataset.json").read_bytes()
        data = json.loads(data_bytes)
        if sha(data_bytes) != manifest["content_sha256"]:
            raise ValueError
        if manifest["row_count"] != len(data["goods"]):
            raise ValueError
        if manifest["counts_by_section"] != {s: len(data[s]) for s in SECTIONS}:
            raise ValueError
        if manifest["quality"] != quality_summary(data):
            raise ValueError
        for key in ("schema_version", "dataset_type", "data_origin", "data_cutoff_at",
                    "coverage_gaps", "rank_scope", "filters", "complete", "truncated",
                    "requested_time_range", "actual_time_ranges", "versions"):
            if manifest[key] != data[key]:
                raise ValueError
        if data["coverage_gaps"] and data["complete"] and data.get("export_scope") not in ("user-file", "monitor",'published-edition'):
            raise ValueError
        if data.get('export_scope')=='published-edition':
            if (data.get('stage')!='published' or str(UUID(data['dataset_id']))!=manifest.get('dataset_id')
                    or manifest.get('stage')!='published' or data['filters'].get('dataset_id')!=data['dataset_id']):
                raise ValueError
        if data.get("export_scope") == "user-file" and (
                manifest.get("source_file") != data["source_file"] or data["complete"] == data["truncated"]):
            raise ValueError
        if (root / "field-quality.csv").read_bytes() != csv_bytes(QUALITY_COLUMNS, quality_rows(data)):
            raise ValueError
        if "survey.csv" in names and (root / "survey.csv").read_bytes() != csv_bytes(
                SURVEY_COLUMNS, survey_rows(data)):
            raise ValueError
        if data["dataset_type"] == "survey-candidates" and "survey.csv" not in names:
            raise ValueError
        if (root / "query.sql").read_text() != data["query_sql"]:
            raise ValueError
        if json.loads((root / "query-params.json").read_bytes()) != data["query_params"]:
            raise ValueError
        if sha((root / "query.sql").read_bytes()) != manifest["query_hash"]:
            raise ValueError
        return {"status": "ok", "row_count": manifest["row_count"],
                "content_sha256": manifest["content_sha256"]}
    except (OSError, ValueError, TypeError, KeyError):
        raise CoreError("INVALID_DATASET_PACKAGE", "validation") from None

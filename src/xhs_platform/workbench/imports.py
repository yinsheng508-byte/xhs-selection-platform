"""Operator file imports. Catalog data and file provenance, never monitor runs."""

import csv
import hashlib
import io
import json
from zipfile import BadZipFile

from sqlalchemy import case, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert

from xhs_platform.catalog.store import audit
from xhs_platform.contracts.core import CoreError, Source, count, money, platform_id
from xhs_platform.db.catalog_schema import goods, shops, source_hits
from xhs_platform.monitoring.schema import goods_monitor_targets, shop_monitor_targets
from xhs_platform.reports.datasets.file_source import timestamp

MAX_BYTES = 20 * 1024 * 1024
MAX_ROWS = 50000
ALIASES = {
    "goods_id": ("goods_id", "商品ID"),
    "seller_id": ("seller_id", "店铺ID"),
    "title": ("title", "商品标题", "商品名称"),
    "name": ("name", "店铺名称"),
    "goods_url": ("goods_url", "商品链接"),
    "shop_url": ("shop_url", "店铺链接"),
    "current_price": ("current_price", "商品价格", "价格（元）"),
    "current_sales": ("current_sales", "商品销量", "店铺销量", "销量"),
    "sales_text": ("sales_text", "原始销量文本"),
    "sales_precision": ("sales_precision", "累计销量精度", "销量精度"),
    "sales_observed_at": (
        "sales_observed_at",
        "observed_at",
        "销量观测时间",
        "采集时间",
        "观测时间",
    ),
    "current_fans": ("current_fans", "店铺粉丝数"),
    "fans_precision": ("fans_precision", "店铺粉丝精度"),
    "fans_observed_at": ("fans_observed_at", "店铺粉丝观测时间"),
}
TABLES = {"goods": goods, "shop": shops}
KEYS = {"goods": "goods_id", "shop": "seller_id"}


def invalid(message):
    return CoreError("IMPORT_INVALID_FILE", "validation", message=message)


def parse_file(content, filename, kind, sheet=None):
    if kind not in TABLES or not content or len(content) > MAX_BYTES:
        raise invalid("请选择商品或店铺文件，文件须小于20MiB")
    workbook = None
    try:
        if filename.lower().endswith(".csv"):
            rows = iter(csv.reader(io.StringIO(content.decode("utf-8-sig"))))
            header = next(rows, [])
            sheet_name = "CSV"
        elif filename.lower().endswith(".xlsx"):
            from openpyxl import load_workbook

            workbook = load_workbook(
                io.BytesIO(content), read_only=True, data_only=False, keep_links=False
            )
            choices = []
            for page in workbook:
                if sheet and page.title != sheet:
                    continue
                for row in page.iter_rows(max_row=50):
                    names = [str(c.value).strip() if c.value is not None else "" for c in row]
                    if any(a in names for a in ALIASES[KEYS[kind]]):
                        choices.append((page, row[0].row, names))
                        break
            if len(choices) != 1:
                raise invalid("请填写唯一的数据工作表名称；所选表需包含商品ID或店铺ID列")
            page, header_row, header = choices[0]
            sheet_name = page.title
            rows = page.iter_rows(min_row=header_row + 1)
        else:
            raise invalid("仅支持UTF-8 CSV和XLSX文件")
        header = [str(v).strip() for v in header]
        ignored_columns = [
            h for h in header if h and not any(h in names for names in ALIASES.values())
        ]
        mapping = {
            key: [i for i, name in enumerate(header) if name in aliases]
            for key, aliases in ALIASES.items()
        }
        if not mapping[KEYS[kind]]:
            raise invalid("缺少商品ID或店铺ID列")
        records, errors, duplicate, conflicts = {}, [], 0, set()
        total = 0
        for row_number, raw in enumerate(rows, (header_row + 1) if workbook else 2):
            cells = list(raw)
            values = [c.value for c in cells] if workbook else cells
            if not any(v is not None and str(v).strip() for v in values):
                continue
            total += 1
            if total > MAX_ROWS:
                raise invalid("单个文件最多50000行，请分文件上传")
            try:
                item = {}
                for key, positions in mapping.items():
                    present = []
                    for i in positions:
                        value = values[i] if i < len(values) else None
                        if value is None or str(value).strip() == "":
                            continue
                        if workbook and cells[i].data_type in ("f", "e"):
                            raise ValueError("公式或错误单元格请先转换为原始值")
                        if key.endswith("_id"):
                            if (
                                isinstance(value, (float, bool))
                                or isinstance(value, int)
                                and len(str(value)) > 15
                            ):
                                raise ValueError("ID请使用文本，长数字可能已被Excel舍入")
                            value = platform_id(str(value))
                        elif key in ("current_sales", "current_fans"):
                            value = count(
                                str(int(value))
                                if isinstance(value, float) and value.is_integer()
                                else str(value).strip()
                            )
                        elif key == "current_price":
                            value = str(money(str(value).strip()))
                        elif key.endswith("_observed_at"):
                            value = timestamp(value).isoformat()
                        else:
                            value = str(value).strip()
                            if len(value) > 2048:
                                raise ValueError("字段过长")
                        present.append(value)
                    if present:
                        if any(v != present[0] for v in present):
                            raise ValueError(f"{key}列的值冲突")
                        item[key] = present[0]
                pid = platform_id(item.get(KEYS[kind]))
                for field in ("sales", "fans"):
                    precision = item.get(field + "_precision")
                    if precision and precision not in ("exact", "approximate", "missing"):
                        raise ValueError("精度仅支持exact/approximate/missing")
                    value = item.get("current_" + field)
                    if precision == "missing" and value is not None:
                        raise ValueError("missing精度不能带数值")
                    if (
                        precision == "approximate"
                        and field == "sales"
                        and not item.get("sales_text")
                    ):
                        raise ValueError("概数销量需保留sales_text原文")
                if pid in conflicts:
                    errors.append({"row": row_number, "message": "重复ID字段冲突"})
                elif pid in records:
                    if records[pid]["values"] != item:
                        previous = records.pop(pid)
                        errors.extend(
                            [
                                {"row": previous["row"], "message": "重复ID字段冲突"},
                                {"row": row_number, "message": "重复ID字段冲突"},
                            ]
                        )
                        conflicts.add(pid)
                    else:
                        duplicate += 1
                else:
                    records[pid] = {"row": row_number, "values": item}
            except (ValueError, TypeError, ArithmeticError) as exc:
                errors.append({"row": row_number, "message": str(exc)})
        batch = hashlib.sha256(content + kind.encode() + sheet_name.encode()).hexdigest()
        return {
            "batch_id": batch,
            "filename": filename[:256],
            "sheet": sheet_name,
            "kind": kind,
            "total": total,
            "duplicate": duplicate,
            "errors": errors,
            "records": records,
            "ignored_columns": ignored_columns,
        }
    except CoreError:
        raise
    except (ValueError, UnicodeError, OSError, KeyError, StopIteration, BadZipFile) as exc:
        raise invalid("文件无法读取，请核对文件格式和工作表") from exc
    finally:
        if workbook:
            workbook.close()


def chunks(rows):
    for i in range(0, len(rows), 500):
        yield rows[i : i + 500]


def fill_entities(conn, table, key, rows, fields):
    inserted = set()
    for batch in chunks(rows):
        statement = insert(table).values(batch)
        inserted.update(
            conn.scalars(
                statement.on_conflict_do_nothing(index_elements=[key]).returning(table.c[key])
            )
        )
        statement = insert(table).values(batch)
        values = {f: func.coalesce(table.c[f], statement.excluded[f]) for f in fields}
        # A preserved value must not acquire the precision/origin of a different
        # imported value. Fill related metadata only for the matching metric.
        if "current_sales" in fields:
            compatible = or_(
                table.c.current_sales.is_(None),
                table.c.current_sales == statement.excluded.current_sales,
            )
            for field in ("sales_text", "sales_precision"):
                values[field] = case((compatible, values[field]), else_=table.c[field])
        if "fans_source" in fields:
            values["fans_source"] = case(
                (table.c.current_fans.is_(None), values["fans_source"]), else_=table.c.fans_source
            )
        conn.execute(statement.on_conflict_do_update(index_elements=[key], set_=values))
    return inserted


def store_batch(conn, parsed, operator):
    conn.execute(text("SET LOCAL statement_timeout = '30s'"))
    conn.execute(select(func.pg_advisory_xact_lock(func.hashtext("workbench-file-import"))))
    kind, records = parsed["kind"], dict(parsed["records"])
    table, key = TABLES[kind], KEYS[kind]
    existing = {
        r[key]: r
        for r in conn.execute(
            select(table).where(table.c[key].in_(records)).with_for_update()
        ).mappings()
    }
    errors = list(parsed["errors"])
    for pid, item in list(records.items()):
        old = existing.get(pid)
        if old and (
            old["deleted_at"] is not None
            or kind == "goods"
            and old["seller_id"]
            and item["values"].get("seller_id") not in (None, old["seller_id"])
        ):
            errors.append({"row": item["row"], "message": "对象已删除或店铺身份冲突，未覆盖"})
            records.pop(pid)
    shop_rows = {}
    for pid, item in records.items():
        v = item["values"]
        seller = pid if kind == "shop" else v.get("seller_id")
        if seller:
            row = {
                "seller_id": seller,
                "name": v.get("name") if kind == "shop" else None,
                "shop_url": v.get("shop_url"),
                "current_sales": v.get("current_sales") if kind == "shop" else None,
                "sales_text": v.get("sales_text") if kind == "shop" else None,
                "sales_precision": v.get("sales_precision") if kind == "shop" else None,
                "current_fans": v.get("current_fans"),
                "fans_source": "user_file" if v.get("current_fans") is not None else None,
            }
            shop_rows.setdefault(seller, row)
    new_shops = (
        fill_entities(
            conn,
            shops,
            "seller_id",
            list(shop_rows.values()),
            [
                "name",
                "shop_url",
                "current_sales",
                "sales_text",
                "sales_precision",
                "current_fans",
                "fans_source",
            ],
        )
        if shop_rows
        else set()
    )
    if kind == "goods":
        rows = [
            {
                "goods_id": pid,
                **{
                    f: item["values"].get(f)
                    for f in (
                        "title",
                        "goods_url",
                        "seller_id",
                        "current_price",
                        "current_sales",
                        "sales_text",
                        "sales_precision",
                    )
                },
            }
            for pid, item in sorted(records.items())
        ]
        new_ids = fill_entities(
            conn,
            goods,
            "goods_id",
            rows,
            [
                "title",
                "goods_url",
                "seller_id",
                "current_price",
                "current_sales",
                "sales_text",
                "sales_precision",
            ],
        )
    else:
        new_ids = new_shops
    source = Source(source_type="user_input", source_ref=parsed["batch_id"])
    hits = [
        {
            "hit_key": source.key(kind, pid),
            "entity_type": kind,
            "entity_platform_id": pid,
            "source_type": "user_input",
            "source_ref": parsed["batch_id"],
            "metadata_json": {
                "input_kind": "user_file",
                "filename": parsed["filename"],
                "sheet": parsed["sheet"],
                "row": item["row"],
                "operator_id": operator["id"],
                "fields": json.loads(json.dumps(item["values"], default=str)),
            },
        }
        for pid, item in records.items()
    ]
    created_hits = 0
    for batch in chunks(hits):
        created_hits += len(
            list(
                conn.scalars(
                    insert(source_hits)
                    .values(batch)
                    .on_conflict_do_nothing(index_elements=["hit_key"])
                    .returning(source_hits.c.id)
                )
            )
        )
    if created_hits:
        audit(
            conn,
            "workbench_file_import",
            "Imported catalog rows without monitoring",
            len(records),
            actor_type="operator",
            actor_id=str(operator["id"]),
            target_ref=parsed["batch_id"],
        )
    return {
        k: parsed[k]
        for k in ("batch_id", "filename", "sheet", "kind", "total", "duplicate", "ignored_columns")
    } | {
        "inserted": len(new_ids),
        "existing": len(records) - len(new_ids),
        "invalid": len(errors),
        "errors": errors,
    }


def file_members(kind, batch_id=None):
    condition = [
        source_hits.c.entity_type == kind,
        source_hits.c.source_type == "user_input",
        source_hits.c.metadata_json["input_kind"].astext.in_(["user_file", "history_package"]),
    ]
    if batch_id:
        condition.append(source_hits.c.source_ref == batch_id)
    return select(source_hits.c.entity_platform_id).where(*condition)


def catalog_page(conn, kind, batch_id=None, offset=0, search="", view="uploaded"):
    table, key = TABLES[kind], KEYS[kind]
    target = goods_monitor_targets if kind == "goods" else shop_monitor_targets
    label = table.c.title if kind == "goods" else table.c.name
    conditions = [table.c.deleted_at.is_(None)]
    conditions.append(
        target.c.id.is_not(None)
        if view == "monitored"
        else table.c[key].in_(file_members(kind, batch_id))
    )
    if search:
        conditions.append(label.ilike("%" + search + "%") | table.c[key].ilike("%" + search + "%"))
    query = (
        select(
            table.c[key].label("platform_id"),
            label.label("name"),
            table.c.current_sales,
            target.c.status.label("monitor_status"),
        )
        .select_from(table.outerjoin(target, table.c[key] == target.c[key]))
        .where(*conditions)
    )
    total = conn.scalar(select(func.count()).select_from(query.subquery()))
    rows = [
        dict(row)
        for row in conn.execute(query.order_by(table.c[key]).offset(offset).limit(50)).mappings()
    ]
    for row in rows:
        if row["current_sales"] is not None:
            row["current_sales"] = str(row["current_sales"])
    return {"items": rows, "total": total, "offset": offset, "has_more": offset + len(rows) < total}


def batches(conn, kind):
    query = (
        select(
            source_hits.c.source_ref.label("batch_id"),
            func.max(source_hits.c.metadata_json["filename"].astext).label("filename"),
            func.count().label("count"),
            func.max(source_hits.c.hit_at).label("created_at"),
        )
        .where(
            source_hits.c.entity_type == kind,
            source_hits.c.metadata_json["input_kind"].astext.in_(["user_file", "history_package"]),
        )
        .group_by(source_hits.c.source_ref)
        .order_by(func.max(source_hits.c.hit_at).desc())
        .limit(50)
    )
    return {"items": [dict(row) for row in conn.execute(query).mappings()]}

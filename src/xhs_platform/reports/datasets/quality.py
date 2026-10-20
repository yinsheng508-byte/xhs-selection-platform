"""Per-field provenance, without scoring, guessing or changing source facts."""

from xhs_platform.catalog.links import project_links

GOOD_FIELDS = {
    "title": "title",
    "goods_url": "goods_url",
    "shop_url": "shop_url",
    "seller_id": "seller_id",
    "price": "current_price",
    "sales": "current_sales",
}
SHOP_FIELDS = {
    "name": "name",
    "shop_url": "shop_url",
    "fans": "current_fans",
    "sales": "current_sales",
}
NOTE_FIELDS = {
    "title": "title",
    "note_url": "note_url",
    "author_id": "author_id",
    "author_name": "author_name",
    "likes_count": "likes_count",
    "collects_count": "collects_count",
    "comments_count": "comments_count",
}


def attach_quality(row, kind, observations):
    row = project_links(kind, row)
    fields = {"goods": GOOD_FIELDS, "shop": SHOP_FIELDS, "note": NOTE_FIELDS}[kind]
    meta = row.get("current_fields_meta", {})
    quality = {}
    for field, column in fields.items():
        value = row.get(column)
        origin = meta.get(field, {})
        key = origin.get("key")
        observation = observations.get(key)
        numeric = field in (
            "sales",
            "price",
            "fans",
            "likes_count",
            "collects_count",
            "comments_count",
        )
        precision = origin.get("precision")
        reason = "source_missing" if value is None else None
        if value is not None and not observation:
            reason = "provenance_unresolved"
        if numeric and value is not None and precision not in ("exact", "approximate"):
            reason = "provenance_unresolved"
        quality[field] = {
            "field_status": "missing" if value is None else "present",
            "precision": "missing" if value is None and numeric else precision,
            "missing_reason": reason,
            "value_origin": "projection",
            "observation_key": key,
            "observed_at": origin.get("at"),
            "extract_source": origin.get("source"),
            "source_ref": observation.get("source_ref") if observation else None,
            "source_hit_keys": observation.get("source_hit_keys", []) if observation else [],
            "source_resolution": observation.get("source_resolution", "not_recorded")
            if observation
            else "not_recorded",
            "parser_version": observation.get("parser_version") if observation else None,
            "normalization_version": observation.get("normalization_version")
            if observation
            else None,
            "raw_text": (observation.get("raw_text_json", {}).get(field) if observation else None),
            "evidence_ref": observation.get("evidence_ref") if observation else None,
        }
    if kind in ("goods", "shop"):
        for field, derived in row["url_meta"].items():
            id_field = "goods_id" if field == "goods_url" else "seller_id"
            quality[field] = {
                "field_status": "present",
                "precision": None,
                "missing_reason": None,
                "value_origin": "derived_from_identity",
                "rule": derived["rule"],
                "access_status": "unchecked",
                "input_identity_origin": {
                    "field": id_field,
                    "value": row[id_field],
                    "source": "entity_identity"
                    if id_field == "goods_id"
                    else meta.get("seller_id", {}),
                    "scope": row.get("value_scope", "current_catalog_at_read_time"),
                },
                "observation_key": None,
                "observed_at": None,
            }
    if kind == "goods":
        row.update(review_count=None, sales_last_3_months=None)
        for field in ("review_count", "sales_last_3_months"):
            quality[field] = {
                "field_status": "missing",
                "precision": "missing",
                "missing_reason": "unsupported_field",
                "value_origin": "fact",
            }
    row["field_quality"] = quality
    row["missing_fields"] = [k for k, v in quality.items() if v["field_status"] == "missing"]
    return row

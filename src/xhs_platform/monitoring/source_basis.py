"""Versioned field contracts for public display counters, never order truth."""
BASIS_VERSION = 'display-counter-v1'
SOURCES = {
    'goods_h5_display': {'kind':'goods','path':'priceH5.itemAnalysisDataText','unit':'display_count'},
    'shop_ssr_display': {'kind':'shop','path':'baseSellerInfo.salesQuantity','unit':'display_count'},
    'shop_embedded_display': {'kind':'shop','path':'sellerH5.salesVolume','unit':'display_count'},
}


def source_basis(kind, row):
    context = row.get('source_context') or {}
    parser = row.get('parser_version') or ''
    if row.get('origin','native_monitor') != 'native_monitor':
        # A legacy boolean certifies neither field semantics nor copy independence.
        mapped = context.get('source_basis')
        if (context.get('basis_version') == BASIS_VERSION and context.get('basis_calibrated') is True
                and context.get('original_key') and mapped in SOURCES
                and SOURCES[mapped]['kind'] == kind):
            return mapped
        return None
    if kind == 'goods' and parser in {'goods-h5-v1','goods-h5-v2'}:
        return 'goods_h5_display'
    if kind == 'shop' and parser in {'shop-ssr-v1','shop-ssr-v2'}:
        return 'shop_ssr_display'
    if kind == 'shop' and parser in {'goods-h5-v1','goods-h5-v2'}:
        return 'shop_embedded_display'
    return None


def comparable(kind, first, second):
    basis = source_basis(kind, first)
    return basis is not None and basis == source_basis(kind, second)

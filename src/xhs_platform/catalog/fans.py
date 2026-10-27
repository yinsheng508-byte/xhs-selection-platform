"""Shared fan projection choice after the caller verifies seller identity."""
from xhs_platform.contracts.core import utc_time
WEB_FANS={'shop_ssr','goods_detail','http_structured'}


def fan_choice(*,old_source,old_at,old_value,new_source,new_at,new_value,conflict=False):
    if old_at is None:return 'replace'
    old_at,new_at=utc_time(old_at),utc_time(new_at)
    compatible=old_source in WEB_FANS and new_source in WEB_FANS
    if compatible or old_source==new_source:
        if new_at<old_at:return 'keep'
        if new_at==old_at:
            return 'conflict' if conflict or old_value!=new_value else 'keep'
        return 'replace'
    priority={'shop_ssr':3,'goods_detail':3,'http_structured':3,'browser_dom':2,'app_capture':1,'app_detail':1}
    return 'replace' if priority.get(new_source,0)>priority.get(old_source,0) else 'keep'

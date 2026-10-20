"""Small, explicit qualification rules; independent of platform-wide sales>=10."""

import re


def qualifies(fields, options):
    sales = fields.get("sales")
    try:
        if sales is None or int(sales) < options.get("min_sales", 50):
            return False
    except (TypeError, ValueError):
        return False
    if options.get("qualification_rule", "sales") == "ppt":
        title = fields.get("title") or ""
        return bool(re.search(r"PPT|课件|幻灯片|演示文稿|powerpoint", title, re.IGNORECASE)
                    and not re.search(r"定制|代做|代写|代制作|会员|培训班|训练营|软件激活|穿搭|服装|头饰", title, re.IGNORECASE))
    return True

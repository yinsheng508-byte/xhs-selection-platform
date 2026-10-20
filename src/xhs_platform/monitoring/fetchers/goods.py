from xhs_platform.monitoring.fetchers.http import fetch_target


async def fetch_goods(client, goods_id, **budgets):
    if hasattr(client, "fetch_target"):
        return await client.fetch_target("goods", goods_id, **budgets)
    return await fetch_target(client, "goods", goods_id, **budgets)

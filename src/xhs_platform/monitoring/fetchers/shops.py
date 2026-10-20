from xhs_platform.monitoring.fetchers.http import fetch_target


async def fetch_shop(client, seller_id, **budgets):
    if hasattr(client, "fetch_target"):
        return await client.fetch_target("shop", seller_id, **budgets)
    return await fetch_target(client, "shop", seller_id, **budgets)

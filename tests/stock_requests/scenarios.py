"""A no-money scenario for the store request write."""


def request_stock(request, engine):
    from sqlalchemy import select

    from erpclaw_core import models as m
    from erpclaw_core.common import company_ctx
    from erpclaw_stock import service as stock

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        if not stock.warehouses(ctx):
            stock.create_warehouse(ctx, "Main Warehouse", default=True)
        stock.create_warehouse(ctx, "Leeds")
        item_id = conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == ctx.company_id, m.item.c.name == "Copper Wire")).scalar_one()
        stock.make_stock_item(ctx, item_id, "moving_average")
    return ({"source": "Main Warehouse", "target": "Leeds",
             "lines": [{"item": "Copper Wire", "quantity": "10"}]},
            "Leeds asks Main Warehouse for 10 Copper Wire.")


NO_MONEY_SCENARIOS = {"request_stock": request_stock}

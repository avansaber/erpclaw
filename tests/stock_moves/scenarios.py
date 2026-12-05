"""A money scenario for the stock move write."""
from sqlalchemy import select


def move_stock(request, engine):
    from erpclaw_core import approvals
    from erpclaw_core import models as m
    from erpclaw_core.common import company_ctx
    from erpclaw_core.plugins import REGISTRY
    from erpclaw_stock import service as stock

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        stock.create_warehouse(ctx, "Main Warehouse", default=True)
        stock.create_warehouse(ctx, "Leeds")
        item = conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == ctx.company_id, m.item.c.name == "Copper Wire")).scalar_one()
        stock.make_stock_item(ctx, item, "fifo")
    card = approvals.propose(engine, REGISTRY.contracts["record_opening_stock"], {"lines": [
        {"item": "Copper Wire", "warehouse": "Main Warehouse", "quantity": "100", "rate": "12.00"}]})
    assert card.status == "card", (card.status, card.text)
    assert approvals.approve(engine, card.approval_id, card.digest).status == "committed"
    return ({"source": "Main Warehouse", "target": "Leeds", "lines": [{"item": "Copper Wire", "quantity": "30"}]},
            "Move 30 Copper Wire from Main Warehouse to Leeds at book cost.")


MONEY_SCENARIOS = {"move_stock": move_stock}

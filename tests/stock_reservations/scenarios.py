"""No-money scenarios for the reservation writes: promising stock, and freeing it back."""
from erpclaw_core.common import Refusal


def _ready(engine):
    from sqlalchemy import select

    from erpclaw_core import approvals
    from erpclaw_core import models as m
    from erpclaw_core.common import company_ctx
    from erpclaw_core.plugins import REGISTRY
    from erpclaw_stock import service as stock

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        try:
            stock.create_warehouse(ctx, "Main Warehouse", default=True)
        except Refusal:
            pass
        item_id = conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == ctx.company_id, m.item.c.name == "Copper Wire")).scalar_one()
        try:
            stock.make_stock_item(ctx, item_id, "moving_average")
        except Refusal:
            pass
    card = approvals.propose(engine, REGISTRY.contracts["record_opening_stock"], {"lines": [
        {"item": "Copper Wire", "warehouse": "Main Warehouse", "quantity": "100", "rate": "12.00"}]})
    assert card.status == "card", (card.status, card.text)
    assert approvals.approve(engine, card.approval_id, card.digest).status == "committed"


def reserve_stock(request, engine):
    _ready(engine)
    return ({"item": "Copper Wire", "quantity": "10", "purpose": "Job 12"},
            "Reserve 10 Copper Wire for Job 12.")


def release_reservation(request, engine):
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    _ready(engine)
    card = approvals.propose(engine, REGISTRY.contracts["reserve_stock"],
                             {"item": "Copper Wire", "quantity": "10", "purpose": "Job 12"})
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    return ({"reservation": out.data["number"]}, f"Free {out.data['number']} back.")


NO_MONEY_SCENARIOS = {"reserve_stock": reserve_stock, "release_reservation": release_reservation}

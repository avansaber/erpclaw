"""Scenario for the count-plan write: it freezes money figures in its own table and posts nothing."""
from sqlalchemy import select


def _run(engine, name: str, args: dict):
    """One approved card through the real path; the tests fail otherwise."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def _stocked(engine, warehouse: str = "Main Store"):
    """Copper Wire kept in stock in one warehouse; returns the warehouse name."""
    from erpclaw_core import models as m
    from erpclaw_core.common import company_ctx
    from erpclaw_stock import service as stock

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        stock.create_warehouse(ctx, warehouse, default=True)
        item = conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == ctx.company_id, m.item.c.name == "Copper Wire")).scalar_one()
        stock.make_stock_item(ctx, item, "moving_average")
    return warehouse


def plan_stock_count(request, engine):
    warehouse = _stocked(engine)
    _run(engine, "record_opening_stock",
         {"lines": [{"item": "Copper Wire", "warehouse": warehouse,
                     "quantity": "10", "rate": "20.00"}]})
    return ({"warehouse": warehouse},
            f"Plan the count of {warehouse}.")


NO_MONEY_SCENARIOS = {"plan_stock_count": plan_stock_count}

NO_MONEY_UPDATES = {"plan_stock_count": {"stock_count_plan": None, "stock_count_line": None}}

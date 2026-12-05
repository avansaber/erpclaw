"""A money scenario for the count sheet write."""
from sqlalchemy import select


def _run(engine, name: str, args: dict):
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def _stocked(engine, warehouse: str = "Main Store"):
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


def record_count_sheet(request, engine):
    warehouse = _stocked(engine)
    _run(engine, "record_opening_stock",
         {"lines": [{"item": "Copper Wire", "warehouse": warehouse,
                     "quantity": "10", "rate": "20.00"}]})
    planned = _run(engine, "plan_stock_count", {"warehouse": warehouse})
    number = planned.data["number"]
    return ({"plan": number, "lines": [{"item": "Copper Wire", "quantity": "9"}]},
            f"Enter the count for {number}: 9 Copper Wire.")


MONEY_SCENARIOS = {"record_count_sheet": record_count_sheet}

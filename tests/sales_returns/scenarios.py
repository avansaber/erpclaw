"""Money-table scenario for returning sold goods: an order taken and delivered first, then part of the
delivery comes back; the cost posts back."""
from __future__ import annotations


def record_sales_return(request, engine):
    from datetime import date

    from sqlalchemy import select

    from erpclaw_core import approvals
    from erpclaw_core import models as m
    from erpclaw_core.common import company_ctx, new_id
    from erpclaw_core.plugins import REGISTRY
    from erpclaw_stock import service as stock
    from erpclaw_stock.service import Trusted

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        warehouse = stock.create_warehouse(ctx, "Main Store", default=True)
        item = conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == ctx.company_id, m.item.c.name == "Copper Wire")).scalar_one()
        stock.make_stock_item(ctx, item, "moving_average")
        trusted = Trusted("the record_sales_return scenario's starting stock")
        stock.receive(ctx, f"pr-{new_id()[:8]}", item, warehouse, "10", "20.00",
                      date(2026, 10, 1), trusted=trusted)
        trusted.verify(ctx)
    card = approvals.propose(engine, REGISTRY.contracts["create_sales_order"],
                             {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "6"}],
                              "delivery_date": "2026-11-30"})
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    number = out.data["number"]
    card = approvals.propose(engine, REGISTRY.contracts["deliver_order"], {"order": number})
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    note = out.data["number"]
    return ({"delivery": note, "items": [{"item": "Copper Wire", "quantity": "2"}]},
            f"Hooli sent back 2 Copper Wire from delivery {note}. Record the return.")


MONEY_SCENARIOS = {"record_sales_return": record_sales_return}

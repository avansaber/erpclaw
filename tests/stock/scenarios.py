"""Money scenarios for the stock documents the stock plugin posts."""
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


def record_opening_stock(request, engine):
    warehouse = _stocked(engine)
    return ({"lines": [{"item": "Copper Wire", "warehouse": warehouse,
                        "quantity": "10", "rate": "20.00"}]},
            "Record 10 Copper Wire on hand at 20.00 each when the books began.")


def record_goods_received(request, engine):
    _stocked(engine)
    _run(engine, "add_supplier", {"name": "Copperline Metals"})
    return ({"supplier": "Copperline Metals", "settlement": "still_owed",
             "lines": [{"item": "Copper Wire", "quantity": "10", "rate": "20.00"}]},
            "Record 10 Copper Wire received from Copperline Metals at 20.00 each, still owed.")


def reverse_goods_received(request, engine):
    _stocked(engine)
    _run(engine, "add_supplier", {"name": "Copperline Metals"})
    out = _run(engine, "record_goods_received",
               {"supplier": "Copperline Metals", "settlement": "still_owed",
                "lines": [{"item": "Copper Wire", "quantity": "10", "rate": "20.00"}]})
    return ({"delivery": out.data["number"]},
            f"Reverse goods received {out.data['number']}.")


def record_stock_count(request, engine):
    warehouse = _stocked(engine)
    _run(engine, "record_opening_stock",
         {"lines": [{"item": "Copper Wire", "warehouse": warehouse,
                     "quantity": "10", "rate": "20.00"}]})
    return ({"lines": [{"item": "Copper Wire", "counted": "9"}]},
            "Count 9 Copper Wire on hand.")


def write_off_stock(request, engine):
    warehouse = _stocked(engine)
    _run(engine, "record_opening_stock",
         {"lines": [{"item": "Copper Wire", "warehouse": warehouse,
                     "quantity": "10", "rate": "20.00"}]})
    return ({"item": "Copper Wire", "quantity": "2", "reason": "damaged in storage"},
            "Write off 2 Copper Wire damaged in storage.")


def cancel_stock_movement(request, engine):
    warehouse = _stocked(engine)
    out = _run(engine, "record_opening_stock",
               {"lines": [{"item": "Copper Wire", "warehouse": warehouse,
                           "quantity": "10", "rate": "20.00"}]})
    return ({"document": out.data["number"], "date": "2026-10-26"},
            f"Cancel opening stock {out.data['number']}.")


MONEY_SCENARIOS = {"record_opening_stock": record_opening_stock,
                   "record_goods_received": record_goods_received,
                   "reverse_goods_received": reverse_goods_received,
                   "record_stock_count": record_stock_count,
                   "write_off_stock": write_off_stock,
                   "cancel_stock_movement": cancel_stock_movement}

"""No-money scenarios for the barcode writes."""
from sqlalchemy import select


def _run(engine, name: str, args: dict):
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def _stocked(engine):
    from erpclaw_core import models as m
    from erpclaw_core.common import company_ctx
    from erpclaw_stock import service as stock

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        stock.create_warehouse(ctx, "Main Store", default=True)
        item = conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == ctx.company_id, m.item.c.name == "Copper Wire")).scalar_one()
        stock.make_stock_item(ctx, item, "moving_average")


def add_barcode(request, engine):
    _stocked(engine)
    return ({"code": "5901234123457", "item": "Copper Wire", "type": "EAN-13"},
            "Add barcode 5901234123457 to Copper Wire.")


def remove_barcode(request, engine):
    _stocked(engine)
    _run(engine, "add_barcode", {"code": "5901234123457", "item": "Copper Wire", "type": "EAN-13"})
    return ({"code": "5901234123457"},
            "Remove barcode 5901234123457.")


NO_MONEY_SCENARIOS = {"add_barcode": add_barcode, "remove_barcode": remove_barcode}

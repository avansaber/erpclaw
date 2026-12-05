"""Scenarios for receiving goods against an order and cancelling a receipt."""

from erpclaw_core.common import company_ctx


def _run(engine, name: str, args: dict):
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def _stocked(engine):
    from sqlalchemy import select

    from erpclaw_core import models as m
    from erpclaw_stock import service as stock

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        try:
            stock.create_warehouse(ctx, "Main Warehouse", default=True)
        except Exception:
            pass
        for name in ("Circuit Board", "Copper Wire"):
            item = conn.execute(select(m.item.c.id).where(
                m.item.c.company_id == ctx.company_id, m.item.c.name == name)).scalar_one_or_none()
            if item is not None:
                try:
                    stock.make_stock_item(ctx, item, "fifo")
                except Exception:
                    pass


def receive_purchase_order(request, engine):
    _run(engine, "add_supplier", {"name": "Elm Bearing Foundry"})
    _stocked(engine)
    made = _run(engine, "create_purchase_order", {
        "supplier": "Elm Bearing Foundry", "delivery_date": "2026-11-20",
        "lines": [{"item": "Circuit Board", "quantity": "10", "rate": "30.00"}]})
    number = made.data["number"]
    return ({"order": number, "lines": [{"item": "Circuit Board", "received": "6"}]},
            f"Receive 6 Circuit Board on {number}.")


def cancel_purchase_receipt(request, engine):
    args, _words = receive_purchase_order(request, engine)
    made = _run(engine, "receive_purchase_order", args)
    number = made.data["number"]
    return ({"receipt": number}, f"Cancel purchase receipt {number}.")


MONEY_SCENARIOS = {
    "receive_purchase_order": receive_purchase_order,
    "cancel_purchase_receipt": cancel_purchase_receipt,
}

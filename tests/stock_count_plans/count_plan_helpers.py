"""Shared stock setup for the count-plan tests: real cards on made-up books."""
from erpclaw_core import approvals
from erpclaw_core.plugins import REGISTRY

DAY = "2026-11-15"
ITEMS = ("Copper Wire", "Circuit Board", "Motor Housing Unit")


def run(engine, name, args):
    """One approved card through the real path."""
    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def stocked(engine, warehouse="Main Warehouse", method="fifo"):
    """The three goods kept in stock in one warehouse; returns its name."""
    from sqlalchemy import select

    from erpclaw_core import models as m
    from erpclaw_core.common import company_ctx
    from erpclaw_stock import service as stock

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        stock.create_warehouse(ctx, warehouse, default=True)
        for name in ITEMS:
            item = conn.execute(select(m.item.c.id).where(
                m.item.c.company_id == ctx.company_id, m.item.c.name == name)).scalar_one()
            stock.make_stock_item(ctx, item, method)
    return warehouse


def opening(engine, lines, day=DAY, warehouse="Main Warehouse"):
    """Opening stock for the lines, each naming item, quantity and rate."""
    return run(engine, "record_opening_stock", {
        "lines": [{**line, "warehouse": line.get("warehouse", warehouse)} for line in lines], "date": day})


def card_figures(card):
    """Each card row's recorded figures by label, in recording order."""
    out = {label: [] for label, _ in card["lines"]}
    for amount in card.get("amounts", []):
        if amount.get("where") == "lines":
            out[card["lines"][amount["index"]][0]].append(amount["value"])
    return out


def three_lines():
    return [{"item": "Circuit Board", "quantity": "40", "rate": "30.00"},
            {"item": "Copper Wire", "quantity": "60", "rate": "18.00"},
            {"item": "Motor Housing Unit", "quantity": "12", "rate": "66.00"}]


def receive_lots(engine, item, lots, day=DAY, warehouse="Main Warehouse"):
    """Goods with lots in, through the stock service as another plugin's receipt brings
    them: each lot as (number, expiry, quantity, rate); the receipt's lines post against
    the goods-received account."""
    from datetime import date
    from decimal import Decimal

    from sqlalchemy import select

    from erpclaw_core import ledger
    from erpclaw_core import models as m
    from erpclaw_core.common import company_ctx, new_id
    from erpclaw_stock import service as stock

    trusted = stock.Trusted("the count plan tests' receipt")
    voucher = f"gr-{new_id()[:8]}"
    when = date.fromisoformat(day)
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        item_id = conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == ctx.company_id, m.item.c.name == item)).scalar_one()
        place = next(row["id"] for row in stock.warehouses(ctx) if row["name"] == warehouse)
        lines = [{"item": item_id, "warehouse": place, "qty": qty, "rate": rate, "lot": lot, "expiry": expiry}
                 for lot, expiry, qty, rate in lots]
        out = stock.receive_in(ctx, "purchase_receipt", voucher, when, lines, trusted=trusted)
        moved = [ledger.Line(x["account"], debit=Decimal(x["debit"]), credit=Decimal(x["credit"]))
                 for x in out["ledger_lines"]]
        held = sum((Decimal(x["debit"]) - Decimal(x["credit"]) for x in out["ledger_lines"]), Decimal(0))
        owed = ledger.account_by_type(ctx, "stock_received_not_billed")["id"]
        ledger.post(ctx, when, "purchase_receipt", voucher, moved + [ledger.Line(owed, credit=held)])
        trusted.verify(ctx)
    return voucher

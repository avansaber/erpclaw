"""Shared setup for the purchase follow-up reads and the confirmation card.

Orders go through the order card's own preview and commit. Receipt, bill and
credit rows are fixed rows, so these tests do not depend on the cards that write them;
refusals and guards they own are not planted around. Dates the mail card owns
are fixed the same way.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import masters
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id, now
from erpclaw_purchases import orders, progress
from erpclaw_purchases import order_tables as ot
from erpclaw_purchases.tables import purchase_bill, purchase_bill_line

SUPPLIER = "Elm Bearing Foundry"
WIRE = "Copper Wire"
BOARD = "Circuit Board"
HOUSING = "Motor Housing Unit"
DELIVERY = "2026-11-20"
ACCOUNT = "Electricity"
DAY = date(2026, 11, 15)


def context(conn):
    return company_ctx(conn)


def add_supplier(ctx, name: str = SUPPLIER, **fields) -> dict:
    pid = masters.create_party(ctx, "supplier", name, **fields)
    return dict(ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == pid)).mappings().one())


def make_stock(ctx, name: str) -> None:
    item = masters.find_item(ctx, name)
    masters.mark_stock_item(ctx, item["id"])


def commit_order(ctx, args: dict, key: str | None = None) -> dict:
    out = orders.commit(ctx, orders.CreatePurchaseOrder.model_validate(args),
                        key or f"key-{now().microsecond}-{new_id()[:8]}")
    return dict(ctx.conn.execute(select(ot.purchase_order).where(
        ot.purchase_order.c.company_id == ctx.company_id,
        ot.purchase_order.c.number == out.data["number"])).mappings().one())


def stock_order(ctx, supplier: str = SUPPLIER, delivery: str = DELIVERY, lines=None) -> dict:
    """A submitted order of stock lines through the card's commit."""
    if lines is None:
        lines = [{"item": BOARD, "quantity": "10", "rate": "30.00"}]
    for line in lines:
        make_stock(ctx, line["item"])
    return commit_order(ctx, {"supplier": supplier, "delivery_date": delivery, "lines": lines})


def order_lines(ctx, order: dict) -> list[dict]:
    return progress.order_lines(ctx, order["id"])


def refresh(ctx, order: dict) -> str:
    """The stored status after recompute, as the moving cards leave it."""
    return progress.recompute_status(ctx, dict(ctx.conn.execute(select(ot.purchase_order).where(
        ot.purchase_order.c.id == order["id"])).mappings().one()))


def plant_receipt(ctx, order, number: str, accepted: str, rate: str = "30.00",
                  rejected: str = "0", line_no: int = 1, on: date = DAY):
    rid = new_id()
    ctx.conn.execute(ot.purchase_receipt.insert().values(
        id=rid, company_id=ctx.company_id, number=number, order_id=order["id"],
        supplier_id=order["supplier_id"], receipt_date=on, currency="USD",
        total=Decimal(accepted) * Decimal(rate), status="open", created_at=now()))
    rlid = new_id()
    ctx.conn.execute(ot.purchase_receipt_line.insert().values(
        id=rlid, company_id=ctx.company_id, receipt_id=rid,
        order_line_id=order_lines(ctx, order)[line_no - 1]["id"], currency="USD", line_no=line_no,
        received=Decimal(accepted) + Decimal(rejected), rejected=Decimal(rejected),
        accepted=Decimal(accepted), rate=Decimal(rate), amount=Decimal(accepted) * Decimal(rate)))
    return rid, rlid


def _expense_account(ctx) -> str:
    return ctx.conn.execute(select(m.account.c.id).where(
        m.account.c.company_id == ctx.company_id, m.account.c.number == "6200")).scalar_one()


def plant_bill(ctx, order, number: str, lines, status: str = "submitted", rline=None) -> str:
    """A bill with goods lines, each (order line number, quantity, rate, cleared).

    Planted as a draft with its lines, then submitted: the bill's own rule.
    With `rline`, every line bills that receipt line.
    """
    bid = new_id()
    total = sum(Decimal(q) * Decimal(r) for _, q, r, _ in lines)
    ctx.conn.execute(purchase_bill.insert().values(
        id=bid, company_id=ctx.company_id, number=number, supplier_id=order["supplier_id"],
        bill_date=DAY, due_date=date(2026, 12, 15), currency="USD", total=total, status="draft",
        created_at=now(), functional_currency="USD", functional_total=total))
    olines = order_lines(ctx, order)
    for n, (line_no, qty, rate, cleared) in enumerate(lines, 1):
        ctx.conn.execute(purchase_bill_line.insert().values(
            id=new_id(), company_id=ctx.company_id, bill_id=bid, currency="USD",
            account_id=_expense_account(ctx), amount=Decimal(qty) * Decimal(rate), line_no=n,
            item_id=olines[line_no - 1]["item_id"], order_line_id=olines[line_no - 1]["id"],
            receipt_line_id=rline, quantity=Decimal(qty), rate=Decimal(rate), cleared=cleared))
    if status != "draft":
        assert status == "submitted"
        ctx.conn.execute(purchase_bill.update().where(
            purchase_bill.c.id == bid).values(status="submitted"))
    return bid


def mark_sent(ctx, order: dict, sent_at: date) -> str:
    """The order as the mail card leaves it: sent once, status moved."""
    ctx.conn.execute(ot.purchase_order.update().where(
        ot.purchase_order.c.id == order["id"]).values(sent_at=sent_at))
    return refresh(ctx, order)


def mark_status(ctx, order: dict, status: str) -> None:
    """The stored status, as the card that owns the move leaves it."""
    ctx.conn.execute(ot.purchase_order.update().where(
        ot.purchase_order.c.id == order["id"]).values(status=status))

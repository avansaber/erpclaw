"""Shared setup for the match tolerance, bill cover and discrepancy tests.

Orders and bills go through their own preview and commit; the settings
and the cover go through the new contracts the same way. Receipt, return
and credit rows are fixed rows, so these tests do not depend on the
cards that write them; refusals and guards those cards own are not
planted around.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import masters
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id, now
from erpclaw_purchases import cover, discrepancy, match_settings, orders, progress
from erpclaw_purchases import order_tables as ot
from erpclaw_purchases.tables import purchase_bill, purchase_bill_line

SUPPLIER = "Elm Bearing Foundry"
CITY = "City Power"
WIRE = "Copper Wire"
BOARD = "Circuit Board"
FREIGHT = "Freight"
DELIVERY = "2026-11-20"
ACCOUNT = "Electricity"
DAY = date(2026, 11, 15)


def context(conn):
    return company_ctx(conn, business_date=DAY)


def add_supplier(ctx, name: str = SUPPLIER, **fields) -> dict:
    pid = masters.create_party(ctx, "supplier", name, **fields)
    return dict(ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == pid)).mappings().one())


def add_item(ctx, name: str, rate: str = "28.00", **fields) -> dict:
    iid = masters.create_item(ctx, name, Decimal(rate), **fields)
    return dict(ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id == iid)).mappings().one())


def make_stock(ctx, name: str) -> None:
    item = masters.find_item(ctx, name)
    masters.mark_stock_item(ctx, item["id"])


def commit_order(ctx, args: dict, key: str | None = None) -> dict:
    out = orders.commit(ctx, orders.CreatePurchaseOrder.model_validate(args),
                        key or f"key-{now().microsecond}-{new_id()[:8]}")
    return dict(ctx.conn.execute(select(ot.purchase_order).where(
        ot.purchase_order.c.company_id == ctx.company_id,
        ot.purchase_order.c.number == out.data["number"])).mappings().one())


def service_order(ctx, supplier: str = CITY, item: str = FREIGHT, quantity: str = "10",
                  rate: str = "28.00", account: str = ACCOUNT) -> dict:
    return commit_order(ctx, {"supplier": supplier, "delivery_date": DELIVERY,
                              "lines": [{"item": item, "quantity": quantity, "rate": rate,
                                         "account": account}]})


def stock_order(ctx, supplier: str = SUPPLIER, lines=None) -> dict:
    if lines is None:
        lines = [{"item": BOARD, "quantity": "10", "rate": "30.00"}]
    for line in lines:
        make_stock(ctx, line["item"])
    return commit_order(ctx, {"supplier": supplier, "delivery_date": DELIVERY, "lines": lines})


def record_bill(engine, args: dict):
    """A bill through the real card path: bills open payables, which change only there."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts["record_bill"], args)
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    return out


def plain_bill(engine, supplier: str, amount: str, account: str = ACCOUNT,
               day: date = DAY) -> str:
    return record_bill(engine, {"supplier": supplier, "date": day.isoformat(),
                                "lines": [{"account": account, "amount": amount}]}).data["number"]


def goods_bill(engine, supplier: str, lines: list[dict], day: date = DAY) -> str:
    return record_bill(engine, {"supplier": supplier, "date": day.isoformat(),
                                "lines": lines}).data["number"]


def cancel_bill(engine, number: str) -> None:
    """A submitted bill cancelled through the real card path."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts["cancel_bill"], {"bill": number})
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)


def set_tolerances(ctx, args: dict, key: str | None = None):
    return match_settings.commit(
        ctx, match_settings.SetMatchTolerances.model_validate(args),
        key or f"key-{now().microsecond}-{new_id()[:8]}")


def preview_tolerances(ctx, args: dict):
    return match_settings.preview(ctx, match_settings.SetMatchTolerances.model_validate(args))


def cover_bill(ctx, args: dict, key: str | None = None):
    return cover.commit(ctx, cover.CoverBillWithOrder.model_validate(args),
                        key or f"key-{now().microsecond}-{new_id()[:8]}")


def preview_cover(ctx, args: dict):
    return cover.preview(ctx, cover.CoverBillWithOrder.model_validate(args))


def report(ctx, **fields):
    return discrepancy.get_discrepancy_report(
        ctx, discrepancy.GetDiscrepancyReport.model_validate(fields))


def card_rows(card) -> dict:
    return {label: value for label, value in card.lines}


def row_figures(card) -> dict:
    out: dict[str, list] = {}
    for amount in card.amounts:
        if amount.where == "lines":
            out.setdefault(amount.label, []).append(amount.value)
    return out


def bill_lines(ctx, number: str) -> list[dict]:
    bill = dict(ctx.conn.execute(select(purchase_bill).where(
        purchase_bill.c.company_id == ctx.company_id,
        purchase_bill.c.number == number)).mappings().one())
    return [dict(r) for r in ctx.conn.execute(select(purchase_bill_line).where(
        purchase_bill_line.c.company_id == ctx.company_id,
        purchase_bill_line.c.bill_id == bill["id"]).order_by(
        purchase_bill_line.c.line_no)).mappings()]


def plant_receipt(ctx, order, number, accepted, rate="30.00", rejected="0", line_no=1):
    rid = new_id()
    ctx.conn.execute(ot.purchase_receipt.insert().values(
        id=rid, company_id=ctx.company_id, number=number, order_id=order["id"],
        supplier_id=order["supplier_id"], receipt_date=DAY, currency="USD",
        total=Decimal(accepted) * Decimal(rate), status="open", created_at=now()))
    rlid = new_id()
    lines = progress.order_lines(ctx, order["id"])
    ctx.conn.execute(ot.purchase_receipt_line.insert().values(
        id=rlid, company_id=ctx.company_id, receipt_id=rid,
        order_line_id=lines[line_no - 1]["id"], currency="USD", line_no=line_no,
        received=Decimal(accepted) + Decimal(rejected), rejected=Decimal(rejected),
        accepted=Decimal(accepted), rate=Decimal(rate), amount=Decimal(accepted) * Decimal(rate)))
    return rid, rlid


def plant_return(ctx, order, receipt_id, rline_id, number, quantity, rate="30.00"):
    rid = new_id()
    ctx.conn.execute(ot.purchase_return.insert().values(
        id=rid, company_id=ctx.company_id, number=number, receipt_id=receipt_id,
        supplier_id=order["supplier_id"], return_date=DAY, currency="USD",
        total=Decimal(quantity) * Decimal(rate), created_at=now()))
    ctx.conn.execute(ot.purchase_return_line.insert().values(
        id=new_id(), company_id=ctx.company_id, return_id=rid, receipt_line_id=rline_id,
        currency="USD", line_no=1, quantity=Decimal(quantity),
        value=Decimal(quantity) * Decimal(rate), cost=Decimal(quantity) * Decimal(rate),
        stock_entry_id=new_id()))


def plant_credit(ctx, order, bill_number, number, bill_line_n, quantity, rate="30.00",
                 clearing=None):
    cid = new_id()
    bill = dict(ctx.conn.execute(select(purchase_bill).where(
        purchase_bill.c.company_id == ctx.company_id,
        purchase_bill.c.number == bill_number)).mappings().one())
    ctx.conn.execute(ot.supplier_credit.insert().values(
        id=cid, company_id=ctx.company_id, number=number, bill_id=bill["id"],
        supplier_id=order["supplier_id"], credit_date=DAY, currency="USD",
        total=Decimal(quantity) * Decimal(rate), created_at=now()))
    blines = bill_lines(ctx, bill_number)
    ctx.conn.execute(ot.supplier_credit_line.insert().values(
        id=new_id(), company_id=ctx.company_id, credit_id=cid,
        bill_line_id=blines[bill_line_n - 1]["id"], currency="USD", line_no=1,
        quantity=Decimal(quantity), amount=Decimal(quantity) * Decimal(rate),
        clearing=Decimal(clearing) if clearing is not None else None))


def plant_service_bill(ctx, order, number, lines):
    """A submitted bill of service lines: each (order line number, quantity, rate).

    Planted as a draft with its lines, then submitted: the bill's own rule.
    A service line clears nothing, so its clearing stays null.
    """
    bid = new_id()
    total = sum(Decimal(q) * Decimal(r) for _, q, r in lines)
    ctx.conn.execute(purchase_bill.insert().values(
        id=bid, company_id=ctx.company_id, number=number, supplier_id=order["supplier_id"],
        bill_date=DAY, due_date=date(2026, 12, 15), currency="USD", total=total, status="draft",
        created_at=now(), functional_currency="USD", functional_total=total))
    olines = progress.order_lines(ctx, order["id"])
    for n, (line_no, qty, rate) in enumerate(lines, 1):
        ctx.conn.execute(purchase_bill_line.insert().values(
            id=new_id(), company_id=ctx.company_id, bill_id=bid, currency="USD",
            account_id=olines[line_no - 1]["account_id"],
            amount=Decimal(qty) * Decimal(rate), line_no=n,
            item_id=olines[line_no - 1]["item_id"],
            order_line_id=olines[line_no - 1]["id"],
            quantity=Decimal(qty), rate=Decimal(rate)))
    ctx.conn.execute(purchase_bill.update().where(
        purchase_bill.c.id == bid).values(status="submitted"))
    return bid


def refresh(ctx, order) -> str:
    stored = dict(ctx.conn.execute(select(ot.purchase_order).where(
        ot.purchase_order.c.company_id == ctx.company_id,
        ot.purchase_order.c.id == order["id"])).mappings().one())
    return progress.recompute_status(ctx, stored)

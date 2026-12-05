"""Books and order helpers for the purchase order change, cancel and close tests.

Each test gets fresh books with two suppliers and four items, like the
buying seed. Orders go through the real create card; receipts, bills,
credits and returns are planted as rows, so these tests do not depend on their cards;
the progress the change reads comes from those rows only.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id, now
from erpclaw_core.money import quantize
from erpclaw_purchases import order_tables as ot
from erpclaw_purchases import progress as pg
from erpclaw_purchases import tables as t

TODAY = "2026-11-15"
ELM = "Elm Bearing Foundry"
CITY = "City Power"
BOARD = "Circuit Board"
WIRE = "Copper Wire"
HOUSING = "Motor Housing Unit"
FREIGHT = "Freight"
DELIVERY = "2026-11-20"


@contextmanager
def fresh_books(monkeypatch):
    """Fresh books with two suppliers and four items, like the buying seed."""
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Order Test Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        for supplier in (ELM, CITY):
            card = door.act(eng, "add_supplier", {"name": supplier}, owner)
            assert card["kind"] == "card", card
            assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        for name, price in ((BOARD, "45.00"), (WIRE, "28.00"), (HOUSING, "120.00")):
            card = door.act(eng, "add_item", {"name": name, "price": price, "unit": "each",
                                              "kind": "stock", "valuation_method": "fifo"}, owner)
            assert card["kind"] == "card", card
            assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        card = door.act(eng, "add_item", {"name": FREIGHT, "price": "60.00", "unit": "each",
                                          "kind": "service"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _company_id(eng) -> str:
    with eng.connect() as conn:
        return conn.execute(select(m.company.c.id)).scalar_one()


def _item_id(eng, company_id: str, name: str) -> str:
    with eng.connect() as conn:
        return conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == company_id, m.item.c.name == name)).scalar_one()


def _order(eng, company_id: str, number: str) -> dict:
    with eng.connect() as conn:
        return dict(conn.execute(select(ot.purchase_order).where(
            ot.purchase_order.c.company_id == company_id,
            ot.purchase_order.c.number == number)).mappings().one())


def _lines(eng, company_id: str, order_id: str) -> list[dict]:
    with eng.connect() as conn:
        rows = conn.execute(select(ot.purchase_order_line, m.item.c.name.label("item")).join(
            m.item, (m.item.c.company_id == ot.purchase_order_line.c.company_id)
            & (m.item.c.id == ot.purchase_order_line.c.item_id)).where(
            ot.purchase_order_line.c.company_id == company_id,
            ot.purchase_order_line.c.order_id == order_id).order_by(
            ot.purchase_order_line.c.line_no)).mappings().all()
        return [dict(r) for r in rows]


def make_shop(books):
    eng, owner = books
    company_id = _company_id(eng)
    counters = {"PRN": 0, "RTN": 0, "BILL": 0, "PCN": 0}

    def number(series: str) -> str:
        counters[series] += 1
        return f"{series}-2026-{counters[series]:05d}"

    def mk_order(supplier, lines, delivery_date=DELIVERY, **extra):
        fields = {"supplier": supplier, "delivery_date": delivery_date, "lines": lines, **extra}
        card = door.act(eng, "create_purchase_order", fields, owner)
        assert card["kind"] == "card", card
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        return posted["data"]["number"]

    def order_row(number_):
        return _order(eng, company_id, number_)

    def order_lines(number_):
        return _lines(eng, company_id, _order(eng, company_id, number_)["id"])

    def plant_receipt(number_, item, received, rate=None, rejected="0", rdate=TODAY):
        order = _order(eng, company_id, number_)
        line = next(ln for ln in _lines(eng, company_id, order["id"]) if ln["item"] == item)
        rate_d = Decimal(rate) if rate is not None else Decimal(line["rate"])
        accepted = Decimal(received) - Decimal(rejected)
        amount = quantize(accepted * rate_d, "USD")
        name = number("PRN")
        with eng.begin() as conn:
            receipt_id = new_id()
            conn.execute(ot.purchase_receipt.insert().values(
                id=receipt_id, company_id=company_id, number=name, order_id=order["id"],
                supplier_id=order["supplier_id"], receipt_date=date.fromisoformat(rdate),
                currency="USD", total=amount, status="open", created_at=now()))
            conn.execute(ot.purchase_receipt_line.insert().values(
                id=new_id(), company_id=company_id, receipt_id=receipt_id,
                order_line_id=line["id"], currency="USD", line_no=1, received=Decimal(received),
                rejected=Decimal(rejected), accepted=accepted, rate=rate_d, amount=amount))
        return name

    def plant_return(receipt_number, item, quantity):
        with eng.connect() as conn:
            receipt = dict(conn.execute(select(ot.purchase_receipt).where(
                ot.purchase_receipt.c.company_id == company_id,
                ot.purchase_receipt.c.number == receipt_number)).mappings().one())
            rline = dict(conn.execute(select(ot.purchase_receipt_line).join(
                ot.purchase_order_line, (ot.purchase_order_line.c.company_id
                                         == ot.purchase_receipt_line.c.company_id)
                & (ot.purchase_order_line.c.id == ot.purchase_receipt_line.c.order_line_id)).join(
                m.item, (m.item.c.company_id == ot.purchase_order_line.c.company_id)
                & (m.item.c.id == ot.purchase_order_line.c.item_id)).where(
                ot.purchase_receipt_line.c.company_id == company_id,
                ot.purchase_receipt_line.c.receipt_id == receipt["id"],
                m.item.c.name == item)).mappings().one())
        value = quantize(Decimal(quantity) * Decimal(rline["rate"]), "USD")
        name = number("RTN")
        with eng.begin() as conn:
            return_id = new_id()
            conn.execute(ot.purchase_return.insert().values(
                id=return_id, company_id=company_id, number=name, receipt_id=receipt["id"],
                supplier_id=receipt["supplier_id"], return_date=date.fromisoformat(TODAY),
                currency="USD", total=value, created_at=now()))
            conn.execute(ot.purchase_return_line.insert().values(
                id=new_id(), company_id=company_id, return_id=return_id,
                receipt_line_id=rline["id"], currency="USD", line_no=1,
                quantity=Decimal(quantity), value=value, cost=value,
                stock_entry_id=new_id()))
        return name

    def _expense_account_id():
        with eng.connect() as conn:
            return conn.execute(select(m.account.c.id).where(
                m.account.c.company_id == company_id, m.account.c.number == "6200")).scalar_one()

    def plant_bill(number_, legs, bdate=TODAY):
        order = _order(eng, company_id, number_)
        stored = {ln["item"]: ln for ln in _lines(eng, company_id, order["id"])}
        account_id = _expense_account_id()
        total = sum((quantize(Decimal(qty) * Decimal(rate), "USD") for _, qty, rate in legs), Decimal(0))
        name = number("BILL")
        with eng.begin() as conn:
            bill_id = new_id()
            conn.execute(t.purchase_bill.insert().values(
                id=bill_id, company_id=company_id, number=name, supplier_id=order["supplier_id"],
                bill_date=date.fromisoformat(bdate), due_date=date.fromisoformat(bdate),
                currency="USD", total=total, status="draft", created_at=now(),
                functional_currency="USD", functional_total=total))
            for pos, (item, qty, rate) in enumerate(legs, 1):
                conn.execute(t.purchase_bill_line.insert().values(
                    id=new_id(), company_id=company_id, bill_id=bill_id, currency="USD",
                    account_id=account_id, amount=quantize(Decimal(qty) * Decimal(rate), "USD"),
                    line_no=pos, item_id=stored[item]["item_id"],
                    order_line_id=stored[item]["id"], quantity=Decimal(qty), rate=Decimal(rate)))
            conn.execute(t.purchase_bill.update().where(
                t.purchase_bill.c.id == bill_id).values(status="submitted"))
        return name

    def plant_credit(bill_number, legs):
        with eng.connect() as conn:
            bill = dict(conn.execute(select(t.purchase_bill).where(
                t.purchase_bill.c.company_id == company_id,
                t.purchase_bill.c.number == bill_number)).mappings().one())
            blines = [dict(r) for r in conn.execute(select(t.purchase_bill_line).where(
                t.purchase_bill_line.c.company_id == company_id,
                t.purchase_bill_line.c.bill_id == bill["id"]).order_by(
                t.purchase_bill_line.c.line_no)).mappings()]
        by_no = {int(r["line_no"]): r for r in blines}
        total = sum((quantize(Decimal(qty) * Decimal(by_no[no]["rate"]), "USD") for no, qty in legs),
                    Decimal(0))
        name = number("PCN")
        with eng.begin() as conn:
            credit_id = new_id()
            conn.execute(ot.supplier_credit.insert().values(
                id=credit_id, company_id=company_id, number=name, bill_id=bill["id"],
                supplier_id=bill["supplier_id"], credit_date=date.fromisoformat(TODAY),
                currency="USD", total=total, created_at=now()))
            for pos, (no, qty) in enumerate(legs, 1):
                conn.execute(ot.supplier_credit_line.insert().values(
                    id=new_id(), company_id=company_id, credit_id=credit_id,
                    bill_line_id=by_no[no]["id"], currency="USD", line_no=pos,
                    quantity=Decimal(qty),
                    amount=quantize(Decimal(qty) * Decimal(by_no[no]["rate"]), "USD")))
        return name

    def set_sent(number_, sent=TODAY):
        with eng.begin() as conn:
            conn.execute(ot.purchase_order.update().where(
                ot.purchase_order.c.company_id == company_id,
                ot.purchase_order.c.number == number_).values(sent_at=date.fromisoformat(sent)))

    def refresh_status(number_):
        with eng.begin() as conn:
            ctx = company_ctx(conn)
            order = dict(conn.execute(select(ot.purchase_order).where(
                ot.purchase_order.c.company_id == company_id,
                ot.purchase_order.c.number == number_)).mappings().one())
            pg.recompute_status(ctx, order)
        return _order(eng, company_id, number_)["status"]

    return SimpleNamespace(mk_order=mk_order, order_row=order_row, order_lines=order_lines,
                           plant_receipt=plant_receipt, plant_return=plant_return, plant_bill=plant_bill,
                           plant_credit=plant_credit, set_sent=set_sent, refresh_status=refresh_status,
                           company_id=company_id)

"""Books and helpers for the supplier credit tests.

Each test gets fresh books with two suppliers, two stock items and one service item, like the buying seed. Orders,
bills, payments, holds and credits go through their real cards at the door. The receipt and the return against an
order, and the match tolerances, are planted, so these tests do not depend on their cards: their rows as those cards
store them, and the receipt's and the return's postings through the stock service's trusted path (inventory
against 2300), as the stock tests post a receipt.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, ledger, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id, now
from erpclaw_core.money import quantize
from erpclaw_core.payable_tables import supplier_payable
from erpclaw_purchases import order_tables as ot
from erpclaw_purchases import tables as t
from erpclaw_purchases.bills import live_bill_payments
from erpclaw_purchases.progress import receipt_line_totals
from erpclaw_stock import service as stock
from erpclaw_stock import tables as st
from erpclaw_stock.service import Trusted

TODAY = "2026-11-15"
ELM = "Elm Bearing Foundry"
CITY = "City Power"
BOARD = "Circuit Board"
WIRE = "Copper Wire"
FREIGHT = "Freight"
D = Decimal


class Shop:
    """One test's books and the person who acts on them."""

    def __init__(self, eng, owner):
        self.eng = eng
        self.owner = owner
        self.counters = {"PRN": 0, "RTN": 0}

    # ---------------------------------------------------------------- cards at the door

    def card(self, action: str, fields: dict) -> dict:
        card = door.act(self.eng, action, fields, self.owner)
        assert card["kind"] == "card", card
        return card

    def approve(self, card: dict) -> dict:
        posted = door.approve(self.eng, card["card_id"], card["digest"], self.owner)
        assert posted["kind"] == "posted", posted
        return posted

    def post(self, action: str, fields: dict) -> dict:
        return self.approve(self.card(action, fields))

    def refusal(self, action: str, fields: dict) -> dict:
        out = door.act(self.eng, action, fields, self.owner)
        assert out["kind"] == "refusal", out
        return out

    def read(self, action: str, fields: dict) -> dict:
        out = door.act(self.eng, action, fields, self.owner)
        assert out["kind"] == "read", out
        return out

    def order(self, supplier: str, lines: list[dict]) -> str:
        return self.post("create_purchase_order", {"supplier": supplier, "delivery_date": "2026-11-20",
                                                   "lines": lines})["data"]["number"]

    def bill(self, fields: dict) -> str:
        return self.post("record_bill", fields)["data"]["number"]

    # ---------------------------------------------------------------- planted receipts and returns

    def _number(self, series: str) -> str:
        self.counters[series] += 1
        return f"{series}-2026-{self.counters[series]:05d}"

    def receive(self, order_number: str, item: str, quantity: str, rate: str | None = None) -> str:
        """All of `quantity` accepted on one receipt of the order's line of `item`, at the line's rate unless
        another is given: the receipt's rows, and its posting (inventory debit, 2300 credit)."""
        when = date.fromisoformat(TODAY)
        name = self._number("PRN")
        with self.eng.begin() as conn:
            ctx = company_ctx(conn)
            order = self._order(ctx, order_number)
            line = self._order_line(ctx, order["id"], item)
            rate_d = D(rate) if rate is not None else D(line["rate"])
            amount = quantize(D(quantity) * rate_d, ctx.currency)
            warehouse = conn.execute(select(st.warehouse.c.id).where(
                st.warehouse.c.company_id == ctx.company_id, st.warehouse.c.is_default.is_(True))).scalar_one()
            receipt_id = new_id()
            trusted = Trusted("the supplier credit tests' receipt")
            out = stock.receive_in(ctx, "purchase_receipt", receipt_id, when, [
                {"item": line["item_id"], "warehouse": warehouse, "qty": D(quantity), "rate": rate_d}],
                trusted=trusted)
            conn.execute(ot.purchase_receipt.insert().values(
                id=receipt_id, company_id=ctx.company_id, number=name, order_id=order["id"],
                supplier_id=order["supplier_id"], receipt_date=when, warehouse_id=warehouse,
                currency=ctx.currency, total=amount, status="open", created_at=now()))
            conn.execute(ot.purchase_receipt_line.insert().values(
                id=new_id(), company_id=ctx.company_id, receipt_id=receipt_id, order_line_id=line["id"],
                currency=ctx.currency, line_no=1, received=D(quantity), rejected=D(0), accepted=D(quantity),
                rate=rate_d, amount=amount, stock_entry_id=out["entry_ids"][0]))
            received = ledger.account_by_type(ctx, "stock_received_not_billed")
            net = sum((D(x["debit"]) - D(x["credit"]) for x in out["ledger_lines"]), D(0))
            ledger.post(ctx, when, "purchase_receipt", receipt_id, [
                ledger.Line(x["account"], debit=D(x["debit"]), credit=D(x["credit"]))
                for x in out["ledger_lines"]] + [ledger.Line(received["id"], credit=net)])
            trusted.verify(ctx)
        return name

    def send_back(self, receipt_number: str, quantity: str) -> str:
        """`quantity` of the receipt's one line back to the supplier, never more than it still holds: the
        return's rows at the receipt line's rate, and its posting (2300 debit, inventory credit)."""
        when = date.fromisoformat(TODAY)
        name = self._number("RTN")
        with self.eng.begin() as conn:
            ctx = company_ctx(conn)
            receipt = dict(conn.execute(select(ot.purchase_receipt).where(
                ot.purchase_receipt.c.company_id == ctx.company_id,
                ot.purchase_receipt.c.number == receipt_number)).mappings().one())
            rline = dict(conn.execute(select(ot.purchase_receipt_line).where(
                ot.purchase_receipt_line.c.company_id == ctx.company_id,
                ot.purchase_receipt_line.c.receipt_id == receipt["id"])).mappings().one())
            totals = receipt_line_totals(ctx, rline["id"])
            assert D(quantity) <= totals["accepted"] - totals["returned"], totals
            value = quantize(D(quantity) * totals["rate"], ctx.currency)
            return_id = new_id()
            trusted = Trusted("the supplier credit tests' return")
            out = stock.return_out(ctx, "purchase_return", return_id, when, receipt["id"], 1, D(quantity),
                                   trusted=trusted)
            conn.execute(ot.purchase_return.insert().values(
                id=return_id, company_id=ctx.company_id, number=name, receipt_id=receipt["id"],
                supplier_id=receipt["supplier_id"], return_date=when, currency=ctx.currency, total=value,
                created_at=now()))
            conn.execute(ot.purchase_return_line.insert().values(
                id=new_id(), company_id=ctx.company_id, return_id=return_id, receipt_line_id=rline["id"],
                currency=ctx.currency, line_no=1, quantity=D(quantity), value=value, cost=D(out["cost"]),
                stock_entry_id=out["entry_id"]))
            received = ledger.account_by_type(ctx, "stock_received_not_billed")
            net = sum((D(x["debit"]) - D(x["credit"]) for x in out["ledger_lines"]), D(0))
            ledger.post(ctx, when, "purchase_return", return_id, [
                ledger.Line(x["account"], debit=D(x["debit"]), credit=D(x["credit"]))
                for x in out["ledger_lines"]] + [ledger.Line(received["id"], debit=-net)])
            trusted.verify(ctx)
        return name

    def widen_price_tolerance(self, percent: str) -> None:
        """The company's match settings with the price tolerance at `percent`, as the tolerance card stores
        them; the other settings at their defaults."""
        with self.eng.begin() as conn:
            ctx = company_ctx(conn)
            conn.execute(ot.purchase_match_settings.insert().values(
                company_id=ctx.company_id, quantity_percent="0", price_percent=percent,
                bill_needs_order=False, bill_needs_receipt=True, updated_at=now()))

    # ---------------------------------------------------------------- reads

    @staticmethod
    def _order(ctx, number: str) -> dict:
        return dict(ctx.conn.execute(select(ot.purchase_order).where(
            ot.purchase_order.c.company_id == ctx.company_id,
            ot.purchase_order.c.number == number)).mappings().one())

    @staticmethod
    def _order_line(ctx, order_id: str, item: str) -> dict:
        return dict(ctx.conn.execute(select(ot.purchase_order_line).join(
            m.item, (m.item.c.company_id == ot.purchase_order_line.c.company_id)
            & (m.item.c.id == ot.purchase_order_line.c.item_id)).where(
            ot.purchase_order_line.c.company_id == ctx.company_id,
            ot.purchase_order_line.c.order_id == order_id, m.item.c.name == item)).mappings().one())

    def order_status(self, number: str) -> str:
        with self.eng.connect() as conn:
            return self._order(company_ctx(conn), number)["status"]

    def balance(self, account_number: str) -> Decimal:
        """An account's debit less its credit, from the ledger."""
        with self.eng.connect() as conn:
            rows = conn.execute(select(m.ledger_entry.c.functional_debit, m.ledger_entry.c.functional_credit)
                                .join(m.account, m.account.c.id == m.ledger_entry.c.account_id)
                                .where(m.account.c.number == account_number)).all()
        return sum((D(debit or 0) - D(credit or 0) for debit, credit in rows), D(0))

    def bill_row(self, number: str) -> dict:
        with self.eng.connect() as conn:
            return dict(conn.execute(select(t.purchase_bill).where(
                t.purchase_bill.c.number == number)).mappings().one())

    def item(self, number: str) -> dict:
        """The bill's own payable item."""
        bill = self.bill_row(number)
        with self.eng.connect() as conn:
            return dict(conn.execute(select(supplier_payable).where(
                supplier_payable.c.source_type == "supplier_bill",
                supplier_payable.c.source_id == bill["id"])).mappings().one())

    def outstanding(self, number: str) -> str:
        return str(self.item(number)["outstanding"])

    def payments(self, number: str) -> list[tuple[str, str]]:
        """The payments still standing against the bill's own item: each payment's number and amount."""
        item = self.item(number)
        with self.eng.connect() as conn:
            return [(row["number"], str(row["amount"]))
                    for row in live_bill_payments(company_ctx(conn), item["id"])]

    def allocations(self, credit_number: str) -> list[tuple[str, str]]:
        """Each allocation of the credit: the item's number and the amount, by the item's number."""
        a, c = ot.supplier_credit_allocation, ot.supplier_credit
        with self.eng.connect() as conn:
            rows = conn.execute(select(supplier_payable.c.source_number, a.c.amount).select_from(a).join(
                c, c.c.id == a.c.credit_id).join(supplier_payable, supplier_payable.c.id == a.c.payable_id).where(
                c.c.number == credit_number)).all()
        return sorted((number, str(amount)) for number, amount in rows)

    def credit_lines(self, credit_number: str) -> list[tuple[str, str, str | None]]:
        """Each line of the credit: quantity, amount and clearing, in line order."""
        cl, c = ot.supplier_credit_line, ot.supplier_credit
        with self.eng.connect() as conn:
            rows = conn.execute(select(cl.c.quantity, cl.c.amount, cl.c.clearing).join(
                c, c.c.id == cl.c.credit_id).where(c.c.number == credit_number).order_by(cl.c.line_no)).all()
        return [(str(q), str(a), None if k is None else str(k)) for q, a, k in rows]


def rows(card: dict) -> dict:
    """The card's rows by label: each label's figures, with a repeated label's figures in order."""
    out: dict[str, list] = {}
    for row in card["rows"]:
        out.setdefault(row["label"], []).extend(row["amounts"])
    return out


def values(card: dict) -> dict:
    """The card's row texts by label, a repeated label's texts in order."""
    out: dict[str, list] = {}
    for row in card["rows"]:
        out.setdefault(row["label"], []).append(row["value"])
    return out


def ledger_lines(posted: dict) -> list[tuple]:
    """The posted lines as (account, side, amount, party)."""
    return [(ln["account"], ln["side"], ln["amount"], ln.get("party"))
            for entry in posted["ledger"] for ln in entry["lines"]]


@pytest.fixture
def shop(monkeypatch):
    """Fresh books with Elm and City Power, Circuit Board and Copper Wire in stock, and the Freight service."""
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        books = Shop(eng, door.person(eng))
        books.post("set_up_company", {"name": "Credit Test Co", "currency": "USD", "fiscal_year_start_month": 1,
                                      "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"})
        for supplier in (ELM, CITY):
            books.post("add_supplier", {"name": supplier})
        for name, price in ((BOARD, "45.00"), (WIRE, "28.00")):
            books.post("add_item", {"name": name, "price": price, "unit": "each", "kind": "stock",
                                    "valuation_method": "fifo"})
        books.post("add_item", {"name": FREIGHT, "price": "60.00", "unit": "each", "kind": "service"})
        yield books
    finally:
        drop_everything(eng)
        eng.dispose()


def received_and_billed(shop: Shop, *, quantity: str = "10", order_rate: str = "30.00",
                        bill_rate: str = "30.00", tolerance: str = "10") -> tuple[str, str, str]:
    """An order of `quantity` boards at `order_rate`, all received, then billed in full at `bill_rate`; with
    the price tolerance widened to `tolerance` percent first when the rates differ. Returns the order, receipt
    and bill numbers."""
    if bill_rate != order_rate:
        shop.widen_price_tolerance(tolerance)
    order = shop.order(ELM, [{"item": BOARD, "quantity": quantity, "rate": order_rate}])
    receipt = shop.receive(order, BOARD, quantity)
    bill = shop.bill({"supplier": ELM, "lines": [{"item": BOARD, "quantity": quantity, "rate": bill_rate,
                                                  "order": order, "receipt": receipt}]})
    return order, receipt, bill

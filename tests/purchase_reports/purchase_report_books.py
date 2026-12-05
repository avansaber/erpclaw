"""Made-up buying books for the purchasing report tests, as the worked buying stories have them: a company,
two suppliers and three stock items, each made through its own approved card; and the cards that move an
order (order, receive, return, bill, pay) and the report read, through the door.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m

TODAY = "2026-11-15"
ELM = "Elm Bearing Foundry"
CITY = "City Power"
BOARD = "Circuit Board"
WIRE = "Copper Wire"
HOUSING = "Motor Housing Unit"
DELIVERY = "2026-11-20"
WAREHOUSE = "Main Warehouse"


def setup_books(monkeypatch):
    """Empty books with the two suppliers and the three stock items, each made by its card."""
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        posted(eng, owner, "set_up_company", {
            "name": "Stark Manufacturing", "currency": "USD", "fiscal_year_start_month": 1,
            "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"})
        for name in (ELM, CITY):
            posted(eng, owner, "add_supplier", {"name": name})
        for name, price in ((BOARD, "45.00"), (WIRE, "28.00"), (HOUSING, "90.00")):
            posted(eng, owner, "add_item", {"name": name, "unit": "each", "price": price, "kind": "stock",
                                            "valuation_method": "fifo", "warehouse": WAREHOUSE})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def posted(eng, owner, action: str, fields: dict) -> dict:
    """One card proposed and approved; the tests fail unless it posts. Returns what was posted."""
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", (action, card)
    out = door.approve(eng, card["card_id"], card["digest"], owner)
    assert out["kind"] == "posted", (action, out)
    return out


def order(eng, owner, supplier: str, lines: list[tuple[str, str, str]], **fields) -> str:
    """A purchase order of (item, quantity, rate) lines; returns its number."""
    out = posted(eng, owner, "create_purchase_order", {
        "supplier": supplier, "delivery_date": DELIVERY,
        "lines": [{"item": item, "quantity": qty, "rate": rate} for item, qty, rate in lines], **fields})
    return out["data"]["number"]


def receive(eng, owner, number: str, lines: list[tuple[str, str]]) -> str:
    """Goods received against the order, (item, quantity) lines; returns the receipt's number."""
    out = posted(eng, owner, "receive_purchase_order", {
        "order": number, "lines": [{"item": item, "received": qty} for item, qty in lines]})
    return out["data"]["number"]


def send_back(eng, owner, receipt: str, item: str, quantity: str) -> str:
    out = posted(eng, owner, "return_to_supplier", {
        "receipt": receipt, "lines": [{"item": item, "quantity": quantity, "reason": "failed testing"}]})
    return out["data"]["number"]


def bill(eng, owner, supplier: str, lines: list[tuple[str, str, str, str, str]]) -> str:
    """A bill of goods lines, (item, quantity, rate, order, receipt); returns its number."""
    out = posted(eng, owner, "record_bill", {"supplier": supplier, "lines": [
        {"item": item, "quantity": qty, "rate": rate, "order": number, "receipt": receipt}
        for item, qty, rate, number, receipt in lines]})
    return out["data"]["number"]


def pay(eng, owner, supplier: str, amount: str) -> str:
    out = posted(eng, owner, "pay_supplier", {"supplier": supplier, "amount": amount, "pay_from": "Bank"})
    return out["data"]["number"]


def report(eng, owner, name: str, **fields) -> dict:
    """The report read through the door; the tests fail unless it reads."""
    out = door.act(eng, "get_report", {"report": name, **fields}, owner)
    assert out["kind"] == "read", out
    return out


def refused(eng, owner, name: str, **fields) -> dict:
    """The report read through the door; the tests fail unless it is refused."""
    out = door.act(eng, "get_report", {"report": name, **fields}, owner)
    assert out["kind"] == "refusal", out
    return out


def amounts(out: dict) -> list[tuple]:
    """The read's named amounts: what, of and value, in the order the text shows them."""
    return [(a["what"], a["of"], a["value"]) for a in out["amounts"]]


def balance_2300(eng) -> Decimal:
    """What 2300 Stock Received Not Billed holds: its credits less its debits."""
    le = m.ledger_entry
    with eng.connect() as conn:
        lines = conn.execute(select(le.c.functional_debit, le.c.functional_credit)
                             .join(m.account, m.account.c.id == le.c.account_id)
                             .where(m.account.c.number == "2300")).all()
    return sum((Decimal(credit or 0) - Decimal(debit or 0) for debit, credit in lines), Decimal(0))

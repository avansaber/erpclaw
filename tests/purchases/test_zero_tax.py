"""A bill with a 0% tax posts.

The compute drops a 0% bill's tax: a tax that comes to 0.00 on a bill
is dropped there, so the bill's posting has no 0.00 line. These tests pin
that on the code as it is: a 0% bill posts, no ledger line of its posting
is 0.00, and its debits equal its credits; a 10% bill posts as today.

Deliberately asserts nothing about the bill's stored tax rows or its
card's tax line for the 0% tax: the card brings the 0.00 row back on the bill
and must change no test here.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import new_id

SUPPLIER = "Copperline Metals"
BILL_DATE = "2026-10-21"


def _company(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(select(m.company.c.id)).scalar_one()


def _setup(engine, cid) -> None:
    with engine.begin() as conn:
        conn.execute(m.party.insert().values(id=new_id(), company_id=cid, kind="supplier",
                                             name=SUPPLIER))


def _add_tax(engine, owner, name: str, rate: str) -> None:
    card = door.act(engine, "add_tax_rate", {"name": name, "kind": "purchase", "rate": rate}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted


def _post_bill(engine, owner, lines) -> dict:
    card = door.act(engine, "record_bill", {
        "supplier": SUPPLIER, "lines": lines, "date": BILL_DATE}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _ledger_lines(posted) -> list:
    return posted["ledger"][0]["lines"]


def test_bill_with_a_zero_percent_tax_posts_with_no_zero_line_and_balances(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    _add_tax(engine, owner, "INPUT0", "0")
    posted = _post_bill(engine, owner, [
        {"account": "Electricity", "amount": "250.00", "taxes": ["INPUT0"]}])
    assert posted["data"]["total"] == "250.00"
    lines = _ledger_lines(posted)
    assert lines, posted
    for line in lines:
        assert line["amount"] != "0.00", lines
    debits = sum((Decimal(line["amount"]) for line in lines if line["side"] == "debit"),
                 Decimal("0"))
    credits = sum((Decimal(line["amount"]) for line in lines if line["side"] == "credit"),
                  Decimal("0"))
    assert debits == credits != Decimal("0"), lines


def test_bill_with_a_ten_percent_tax_posts_as_today(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    _add_tax(engine, owner, "INPUT10", "10")
    posted = _post_bill(engine, owner, [
        {"account": "Electricity", "amount": "920.00", "taxes": ["INPUT10"]}])
    assert posted["data"]["total"] == "1012.00"
    assert _ledger_lines(posted) == [
        {"account": "6200", "name": "Electricity", "side": "debit",
         "amount": "920.00", "party": None},
        {"account": "2210", "name": "Tax payable \u2014 INPUT10", "side": "debit",
         "amount": "92.00", "party": None},
        {"account": "2100", "name": "Accounts Payable", "side": "credit",
         "amount": "1012.00", "party": SUPPLIER}]

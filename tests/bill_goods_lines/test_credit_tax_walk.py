"""A random walk of receipts, bills with tax, returns, credits and payments on one order line.

Twelve fixed seeds, about fifteen steps each. After every step: every posting balances; each tax account equals
the stored tax rows that the tax report counts; the supplier account equals the open items less the open credit;
the stock account equals the stock on hand; and the received not billed report equals its account.
"""
from __future__ import annotations

from decimal import Decimal
import random

import pytest
from sqlalchemy import select

from erpclaw_core import door, payables
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_purchases import credits
from erpclaw_purchases import tables as pt
from erpclaw_tax import tables_lines as lt

from test_credit_on_taxed_bill import RECEIVED, ROD, SUPPLIER, Books, tax_account

TAXES = ("INCL10", "INCL5", "ADD3")
PRICES = ("1.43", "3.3333", "11.00", "0.11")


def _try(books, action, **fields) -> bool:
    out = door.act(books.engine, action, fields, books.owner)
    if out["kind"] == "card":
        out = door.approve(books.engine, out["card_id"], out["digest"], books.owner)
    if out["kind"] == "posted":
        return True
    assert out["kind"] == "refusal", out
    return False


def _carries_tax(books, number) -> bool:
    """Whether the bill stored a tax that is not 0.00 (a bill with taxes named can still store none)."""
    with books.engine.connect() as conn:
        bill = conn.execute(select(pt.purchase_bill.c.id).where(pt.purchase_bill.c.number == number)).scalar_one()
        amounts = conn.execute(select(lt.tax_line.c.amount).where(
            lt.tax_line.c.voucher_id == bill, lt.tax_line.c.kind == "tax")).scalars()
        return any(Decimal(str(amount)) != 0 for amount in amounts)


def _check(books):
    with books.engine.connect() as conn:
        ctx = company_ctx(conn)
        for posting in conn.execute(select(m.posting.c.id)).scalars():
            sides = conn.execute(select(m.ledger_entry.c.debit, m.ledger_entry.c.credit).where(
                m.ledger_entry.c.posting_id == posting)).all()
            assert sum(Decimal(str(d)) for d, _ in sides) == sum(Decimal(str(c)) for _, c in sides)
        party = conn.execute(select(m.party.c.id).where(m.party.c.name == SUPPLIER)).scalar_one()
        owed = sum((Decimal(str(i["outstanding"])) for i in payables.open_items(ctx, party)), Decimal(0))
        rest = sum((c["rest"] for c in credits.open_credits(ctx, party)), Decimal(0))
        stock_accounts = list(conn.execute(select(m.account.c.name).where(
            m.account.c.company_id == ctx.company_id, m.account.c.account_type == "stock",
            m.account.c.is_group.is_(False))).scalars())
    for name in TAXES:
        assert books.balance(tax_account(name)) == books.stored_tax(name)
    assert books.supplier() == owed - rest
    assert sum((books.balance(a) for a in stock_accounts), Decimal(0)) == books.on_hand()[1]
    out = door.act(books.engine, "get_report", {"report": "received_not_billed"}, books.owner)
    assert Decimal(out["data"]["total"]) == -books.balance(RECEIVED), out


# Each seed and the credits it takes on bills that store tax; the walk is fixed by its seed, so each count is
# exact, and a seed whose walk takes none is not in the list.
TAXED_CREDITS = {0: 1, 1: 2, 2: 3, 4: 1, 5: 3, 6: 2, 8: 1, 10: 4, 11: 1, 13: 2, 14: 2, 16: 2}


@pytest.mark.parametrize("seed", sorted(TAXED_CREDITS))
def test_the_walk_keeps_the_books_whole(books, seed):
    assert _walk(books, seed) >= TAXED_CREDITS[seed]


def _walk(books, seed) -> int:
    """The walk of one seed; returns how many credits it took on bills that store tax."""
    rnd = random.Random(seed)
    books.tax("INCL10", "10", included=True)
    books.tax("INCL5", "5", included=True)
    books.tax("ADD3", "3")
    books.play("set_match_tolerances", bill_needs_receipt=False, price_percent="5")
    names = list(rnd.sample(TAXES, rnd.randint(1, 3)))
    number = books.order("40", rnd.choice(PRICES), *names)
    receipts, bills, credited = 0, [], 0
    for _ in range(15):
        kind = rnd.choice(["receive", "receive", "bill", "bill", "return", "credit", "credit", "credit", "pay"])
        if kind == "receive":
            receipts += _try(books, "receive_purchase_order", order=number,
                             lines=[{"line": 1, "received": str(rnd.randint(1, 5))}])
        elif kind == "bill":
            out = door.act(books.engine, "record_bill", {"supplier": SUPPLIER, "lines": [
                {"item": ROD, "quantity": str(rnd.randint(2, 6)), "order": number,
                 "taxes": rnd.sample(names, rnd.randint(0, len(names)))}]}, books.owner)
            if out["kind"] == "card":
                bill = books.approve(out)["data"]["number"]
                bills.append((bill, _carries_tax(books, bill)))
        elif kind == "return" and receipts:
            _try(books, "return_to_supplier", receipt=f"PRN-2026-{rnd.randint(1, receipts):05d}",
                 lines=[{"line": 1, "quantity": str(rnd.randint(1, 3))}])
        elif kind == "credit" and bills:
            bill, taxed = rnd.choice(bills)
            took = _try(books, "record_supplier_credit", bill=bill,
                        lines=[{"item": ROD, "quantity": str(rnd.randint(1, 2))}])
            credited += took and taxed
        elif kind == "pay":
            owed = books.supplier()
            if owed > 0:
                _try(books, "pay_supplier", supplier=SUPPLIER, pay_from="Bank",
                     amount=str(min(owed, Decimal(rnd.randint(1, 30)))))
        _check(books)
    return credited


@pytest.fixture
def books(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    made = Books(engine)
    made.set_up()
    return made

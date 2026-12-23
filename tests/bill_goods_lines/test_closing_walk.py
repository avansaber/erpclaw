"""A random walk of receipts, part bills, returns, credits, cancels and payments on one order line, with the
closing step.

Twelve fixed seeds, about fifteen steps each, the price tolerance at 0%, and a fixed tail: units billed ahead
one at a time, then received, then the receipt cancelled. Each seed has floors of its own for
the part bills, cancels, closing rows and opposite rows its walk makes. After every step the checks of the credit
walk hold, and also: when every received unit is billed, received not billed is exactly 0.00; no closing row is
0.00, each one is turned back once at most, and each voucher is posted once; a bill at the order's own price is
never refused for its price; and after every part bill the open balance is the open units at the order's price,
within rounding.
"""
from __future__ import annotations

from collections import Counter
import json
from decimal import Decimal
import random

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_purchases import line_balance as lb
from erpclaw_purchases import order_tables as ot

from test_credit_on_taxed_bill import RECEIVED, ROD, SUPPLIER, Books
from test_credit_tax_walk import _check as _check_credit_walk

PRICES = ("1.43", "3.3333", "11.00", "0.105", "1.4285")
ROUNDING = Decimal("0.05")


def _act(books, action, **fields) -> dict:
    out = door.act(books.engine, action, fields, books.owner)
    if out["kind"] == "card":
        out = door.approve(books.engine, out["card_id"], out["digest"], books.owner)
    assert out["kind"] in ("posted", "refusal"), out
    return out


def _figures(books) -> lb.Figures:
    with books.engine.connect() as conn:
        ctx = company_ctx(conn)
        line = conn.execute(select(ot.purchase_order_line.c.id)).scalar_one()
        return lb.figures(lb.read(ctx, [line])[line])


def _check(books, price: Decimal, part_bill: bool) -> None:
    _check_credit_walk(books)
    now = _figures(books)
    open_balance = -books.balance(RECEIVED)
    assert open_balance == now.o
    if now.u == 0:
        assert open_balance == 0, now
    if part_bill and now.u > 0:
        assert abs(open_balance - now.u * price) <= ROUNDING, (now, open_balance)
    with books.engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(select(ot.purchase_line_settlement)).mappings()]
        keys = Counter(conn.execute(select(m.posting.c.voucher_type, m.posting.c.voucher_id)).all())
    assert all(Decimal(str(r["amount"])) != 0 for r in rows)
    turned = Counter(r["reverses_id"] for r in rows if r["reverses_id"] is not None)
    assert all(n == 1 for n in turned.values())
    assert all(n == 1 for n in keys.values()), [k for k, n in keys.items() if n > 1]


#: What each seed's walk makes at least: part bills, cancels that posted, closing rows, and opposite rows that turn
#: a closing row back. Each seed is checked on its own, so a run that splits the seeds checks each of them.
FLOORS: dict[int, dict[str, int]] = {
    0: {"part": 0, "cancel": 2, "closing": 2, "opposite": 1},
    1: {"part": 1, "cancel": 0, "closing": 0, "opposite": 0},
    2: {"part": 0, "cancel": 1, "closing": 0, "opposite": 0},
    3: {"part": 3, "cancel": 1, "closing": 1, "opposite": 1},
    4: {"part": 1, "cancel": 0, "closing": 0, "opposite": 0},
    5: {"part": 5, "cancel": 0, "closing": 0, "opposite": 0},
    6: {"part": 3, "cancel": 0, "closing": 0, "opposite": 0},
    7: {"part": 2, "cancel": 2, "closing": 1, "opposite": 1},
    8: {"part": 3, "cancel": 0, "closing": 1, "opposite": 1},
    9: {"part": 1, "cancel": 0, "closing": 0, "opposite": 0},
    10: {"part": 4, "cancel": 0, "closing": 1, "opposite": 1},
    11: {"part": 2, "cancel": 0, "closing": 1, "opposite": 1},
}


@pytest.mark.parametrize("seed", range(12))
def test_the_walk_closes_every_line_that_is_all_billed(books, seed):
    seen = _walk(books, seed)
    floor = FLOORS.get(seed)
    assert floor is not None, (seed, seen)
    assert all(seen[k] >= n for k, n in floor.items()), (seed, seen, floor)


def test_the_seeds_make_closing_rows_opposite_rows_part_bills_and_cancels():
    """The floors themselves: every seed has its own, and together they ask for every kind. A seed at a price that
    never rounds (or with a price-included tax) makes no closing row, so its floor for those is 0."""
    assert sorted(FLOORS) == list(range(12))
    assert sum(f["part"] for f in FLOORS.values()) >= 12 and sum(f["cancel"] for f in FLOORS.values()) >= 3
    assert sum(1 for f in FLOORS.values() if f["closing"] > 0 and f["opposite"] > 0) >= 6


def _walk(books, seed) -> Counter:
    rnd = random.Random(seed)
    seen: Counter = Counter()
    books.tax("INCL10", "10", included=True)
    books.tax("INCL5", "5", included=True)
    books.tax("ADD3", "3")
    books.play("add_warehouse", name="Side Store")
    _act(books, "set_match_tolerances", bill_needs_receipt=rnd.random() < 0.5, price_percent="0")
    price = rnd.choice(PRICES)
    taxes = ("INCL10",) if rnd.random() < 0.3 else ()
    number = books.order("40", price, *taxes)
    rate = Decimal(price) / (Decimal("1.1") if taxes else 1)  # goods come in without the tax in their price
    receipts: list[str] = []
    bills: list[str] = []
    for _ in range(15):
        kind = rnd.choice(["receive", "receive", "bill", "bill", "bill", "return", "credit", "cancel_bill",
                           "cancel_receipt", "pay"])
        part_bill = False
        if kind == "receive":
            where = rnd.choice(["Side Store", None])
            fields = {"order": number, "lines": [{"line": 1, "received": str(rnd.randint(1, 4))}]}
            if where:
                fields["warehouse"] = where
            out = _act(books, "receive_purchase_order", **fields)
            if out["kind"] == "posted":
                receipts.append(out["data"]["number"])
        elif kind == "bill":
            line = {"item": ROD, "quantity": str(rnd.randint(1, 3)), "order": number}
            if rnd.random() < 0.5:
                line["rate"] = price
            out = _act(books, "record_bill", supplier=SUPPLIER, lines=[line])
            if out["kind"] == "posted":
                bills.append(out["data"]["number"])
                part_bill = True
            else:
                assert "billed at" not in json.dumps(out), out
        elif kind == "return" and receipts:
            _act(books, "return_to_supplier", receipt=rnd.choice(receipts),
                 lines=[{"line": 1, "quantity": str(rnd.randint(1, 2))}])
        elif kind == "credit" and bills:
            _act(books, "record_supplier_credit", bill=rnd.choice(bills),
                 lines=[{"item": ROD, "quantity": "1"}])
        elif kind == "cancel_bill" and bills:
            out = _act(books, "cancel_bill", bill=rnd.choice(bills))
            seen["cancel"] += out["kind"] == "posted"
        elif kind == "cancel_receipt" and receipts:
            out = _act(books, "cancel_purchase_receipt", receipt=receipts[-1])
            seen["cancel"] += out["kind"] == "posted"
        elif kind == "pay":
            owed = books.supplier()
            if owed > 0:
                _act(books, "pay_supplier", supplier=SUPPLIER, pay_from="Bank",
                     amount=str(min(owed, Decimal(rnd.randint(1, 30)))))
        seen["part"] += part_bill and _figures(books).u > 0
        _check(books, rate, part_bill)
    _tail(books, number, rate)
    with books.engine.connect() as conn:
        turned = conn.execute(select(ot.purchase_line_settlement.c.reverses_id)).scalars().all()
    seen["closing"] = sum(1 for r in turned if r is None)
    seen["opposite"] = sum(1 for r in turned if r is not None)
    return seen


def _tail(books, number: str, rate: Decimal) -> None:
    """The end of every walk: the line is brought even, seven units are billed ahead one at a time, the seven come in
    on one receipt, and that receipt is cancelled. At a price that rounds, the receipt closes what the bills cleared
    beyond the goods' worth, and its cancel turns that closing row back."""
    _act(books, "set_match_tolerances", bill_needs_receipt=False, price_percent="0")
    left = _figures(books).u
    if left < 0:
        _act(books, "receive_purchase_order", order=number, lines=[{"line": 1, "received": str(-left)}])
    elif left > 0:
        _act(books, "record_bill", supplier=SUPPLIER, lines=[{"item": ROD, "quantity": str(left), "order": number}])
    _check(books, rate, False)
    for _ in range(7):
        _act(books, "record_bill", supplier=SUPPLIER, lines=[{"item": ROD, "quantity": "1", "order": number}])
        _check(books, rate, False)
    out = _act(books, "receive_purchase_order", order=number, lines=[{"line": 1, "received": "7"}])
    _check(books, rate, False)
    if out["kind"] == "posted":
        _act(books, "cancel_purchase_receipt", receipt=out["data"]["number"])
        _check(books, rate, False)


@pytest.fixture
def books(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    made = Books(engine)
    made.set_up()
    return made

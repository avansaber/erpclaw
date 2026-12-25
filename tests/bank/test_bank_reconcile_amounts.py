"""The reconcile card rows carry their amounts.

One pair and one open line: every row's amounts equal this shape (Start,
Books total, Statement total, Closing, Difference, the total of the list, one
Open line row and one Pair row with one amount each), row for row. A second
card makes the pair of the engine again and keeps its one link. Fresh made-up
books, through the door.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books

from erpclaw_bank import tables as t
from erpclaw_core import db, door
from erpclaw_core import models as m
from erpclaw_core import setup

CSV = ("date,amount,description,reference\n"
       "2026-01-05,270.00,Bright Dental payment,PAY-1\n"
       "2026-01-31,-12.00,Monthly fee,FEE-JAN\n")
BOOKS_LINE = "No ledger lines post; matching only links lines and stores the checkpoint."


@pytest.fixture
def fresh():
    eng = empty_books()
    try:
        setup.create_company(eng, "Fresh Co")
        db.mark_demo(eng)
        yield eng, door.person(eng)
    finally:
        drop_everything(eng)
        eng.dispose()


def _approve(engine, owner, card):
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _setup(engine, owner):
    _approve(engine, owner, door.act(engine, "add_cash_account", {}, owner))
    _approve(engine, owner, door.act(
        engine, "add_bank_account",
        {"name": "Savings ··4421", "account_no": "··4421"}, owner))
    _approve(engine, owner, door.act(engine, "add_supplier", {"name": "City Power"}, owner))
    _approve(engine, owner, door.act(engine, "add_customer", {"name": "Bright Dental"}, owner))
    _approve(engine, owner, door.act(engine, "record_opening_position", {
        "bank_lines": [{"account": "1120", "amount": "5000.00"}],
        "supplier_lines": [{"supplier": "City Power", "amount": "262.00"}]}, owner))
    _approve(engine, owner, door.act(engine, "record_payment", {
        "customer": "Bright Dental", "amount": "270.00",
        "date": "2026-01-05", "account": "1120"}, owner))
    _approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1120", "file_name": "january.csv", "content": CSV}, owner))


def _by_label(card, label):
    return [row for row in card["rows"] if row["label"] == label]


def _ref(engine, signed: str) -> str:
    with engine.connect() as conn:
        rows = list(conn.execute(select(
            m.posting.c.seq, m.ledger_entry.c.line_no,
            m.ledger_entry.c.functional_debit, m.ledger_entry.c.functional_credit).join(
            m.ledger_entry, m.ledger_entry.c.posting_id == m.posting.c.id).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.account.c.number == "1120").order_by(m.posting.c.seq)).all())
    found = [f"{r.seq}.{r.line_no}" for r in rows
             if r.functional_debit - r.functional_credit == Decimal(signed)]
    assert len(found) == 1, (signed, found)
    return found[0]


def _reconcile(engine, owner):
    card = door.act(engine, "reconcile_account", {
        "account": "1120", "statement": "january.csv",
        "statement_date": "2026-01-31", "closing_balance": "5008.00"}, owner)
    assert card["kind"] == "card", card
    return card


def test_card_rows_carry_their_amounts_like_the_page(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    card = _reconcile(engine, owner)
    assert card["title"] == "Reconcile 1120 Savings ··4421"
    ref = _ref(engine, "270.00")
    rows = [(row["label"], row["value"], row["amounts"]) for row in card["rows"]]
    assert rows[0] == ("Company", "Fresh Co", [])
    assert rows[1:] == [
        ("Statement", "january.csv", []),
        ("Period", "Jan 2026", []),
        ("Start", "5,000.00", ["5000.00"]),
        ("Books total", "+270.00, 1 line", ["270.00"]),
        ("Statement total", "+258.00, 2 lines", ["258.00"]),
        ("Closing", "5,008.00", ["5008.00"]),
        ("Difference", "-262.00", ["-262.00"]),
        ("Total of the list", "0.00, 0 lines", ["0.00"]),
        ("Open line", "Line 2 -12.00: nothing in the books has this amount. Make the entry from this line",
         ["-12.00"]),
        ("Pair", f"Line 1 +270.00 with PAY-2026-00001 ({ref})", ["270.00"]),
    ]
    assert card["books"] == [{"text": BOOKS_LINE, "amount": None}]


def test_a_pair_of_the_engine_is_made_again_on_the_next_card_and_stays_one_link(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    _approve(engine, owner, _reconcile(engine, owner))
    with engine.connect() as conn:
        links = conn.execute(select(t.link.c.id)).scalars().all()
    card = _reconcile(engine, owner)
    ref = _ref(engine, "270.00")
    assert [(row["value"], row["amounts"]) for row in _by_label(card, "Pair")] == [
        (f"Line 1 +270.00 with PAY-2026-00001 ({ref})", ["270.00"])]
    assert [(row["value"], row["amounts"]) for row in _by_label(card, "Open line")] == [
        ("Line 2 -12.00: nothing in the books has this amount. Make the entry from this line", ["-12.00"])]
    assert card["books"] == [{"text": BOOKS_LINE, "amount": None}]
    _approve(engine, owner, card)
    with engine.connect() as conn:
        assert conn.execute(select(t.link.c.id)).scalars().all() == links


def test_a_card_with_more_rows_than_it_holds_counts_the_rest_and_its_figures_still_match():
    from dataclasses import asdict

    from erpclaw_bank.reconcile import CARD_ROWS, _Say
    from erpclaw_core.contracts import Shown, check_card_amounts

    sh = Shown("USD")
    say = _Say(sh, card=True)
    for n in range(CARD_ROWS + 15):
        say.line("Not at the bank yet", f"line {n} {say.signed(Decimal(n) + Decimal('0.25'))}")
    say.finish()
    card = sh.card()
    assert len(card.lines) == CARD_ROWS + 1
    assert card.lines[-1] == ("More", "15 more rows; explain_difference gives them all")
    stored = {"title": card.title, "footer": card.footer, "lines": card.lines, "books": card.books,
              "warnings": card.warnings, "amounts": [asdict(a) for a in card.amounts]}
    check_card_amounts(stored)

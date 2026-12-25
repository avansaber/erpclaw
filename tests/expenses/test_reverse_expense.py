"""Undo an expense by its number, through the door on fresh made-up books."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m

TODAY = "2026-11-17"


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Expense Undo Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _play(eng, owner, name, fields):
    card = door.act(eng, name, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _refuse(eng, owner, name, fields):
    out = door.act(eng, name, fields, owner)
    assert out["kind"] == "refusal", out
    return out


def _expense(eng, owner, date="2026-11-10"):
    _, posted = _play(eng, owner, "record_expense",
                      {"amount": "120.00", "account": "6100", "paid_from": "1100", "date": date})
    return posted["data"]["number"]


def _lines(eng, voucher_type):
    le, p, a = m.ledger_entry, m.posting, m.account
    with eng.connect() as conn:
        rows = conn.execute(select(p.c.posting_date, a.c.number, le.c.debit, le.c.credit).join(
            le, le.c.posting_id == p.c.id).join(a, a.c.id == le.c.account_id).where(
            p.c.voucher_type == voucher_type).order_by(p.c.seq, le.c.line_no)).all()
    return [tuple(r) for r in rows]


def _balance(eng, number):
    le, a = m.ledger_entry, m.account
    with eng.connect() as conn:
        rows = conn.execute(select(le.c.debit, le.c.credit).join(a, a.c.id == le.c.account_id).where(
            a.c.number == number)).all()
    return sum((d - c for d, c in rows), Decimal("0"))


def test_the_card_shows_the_mirror_dated_today_by_default(books):
    eng, owner = books
    number = _expense(eng, owner)
    card = door.act(eng, "reverse_expense", {"expense": number.lower()}, owner)
    assert card["kind"] == "card", card
    rows = {r["label"]: r["value"] for r in card["rows"]}
    assert rows["Expense"] == number
    assert rows["Amount"] == "120.00 USD"
    assert rows["Dated"] == "10 Nov 2026"
    assert rows["Reversal date"] == "17 Nov 2026"
    assert "A closed statement stays closed" in rows["Bank line"]
    books_text = [b["text"] for b in card["books"]]
    assert books_text[:2] == ["6100 Rent: credit 120.00 USD", "1100 Bank: debit 120.00 USD"]
    assert [f["field"] for f in card["filled_in"]] == ["date"]


def test_the_undo_posts_the_exact_mirror_of_every_line(books):
    eng, owner = books
    number = _expense(eng, owner)
    _, posted = _play(eng, owner, "reverse_expense", {"expense": number})
    assert posted["data"] == {"number": number, "amount": "120.00"}
    assert _lines(eng, "supplier_expense") == [
        (date(2026, 11, 10), "6100", Decimal("120.00"), Decimal("0.00")),
        (date(2026, 11, 10), "1100", Decimal("0.00"), Decimal("120.00"))]
    assert _lines(eng, "supplier_expense:reversal") == [
        (date(2026, 11, 17), "6100", Decimal("0.00"), Decimal("120.00")),
        (date(2026, 11, 17), "1100", Decimal("120.00"), Decimal("0.00"))]
    assert _balance(eng, "6100") == Decimal("0")
    assert _balance(eng, "1100") == Decimal("0")


def test_a_second_undo_is_refused(books):
    eng, owner = books
    number = _expense(eng, owner)
    _play(eng, owner, "reverse_expense", {"expense": number})
    refused = _refuse(eng, owner, "reverse_expense", {"expense": number})
    assert refused["code"] == "already_reversed", refused
    assert number in refused["text"]


def test_a_date_before_the_expense_is_refused(books):
    eng, owner = books
    number = _expense(eng, owner)
    refused = _refuse(eng, owner, "reverse_expense", {"expense": number, "date": "2026-11-09"})
    assert refused["code"] == "reversal_before_original", refused
    refused = _refuse(eng, owner, "reverse_expense", {"expense": number, "date": "2026-11-18"})
    assert refused["code"] == "future_date", refused


def test_an_unknown_number_is_refused(books):
    eng, owner = books
    refused = _refuse(eng, owner, "reverse_expense", {"expense": "EXP-2026-00099"})
    assert refused["code"] == "expense_unknown", refused


def test_an_expense_whose_line_a_journal_moved_is_refused_naming_the_journal(books):
    eng, owner = books
    number = _expense(eng, owner)
    _, moved = _play(eng, owner, "recategorize_transaction", {"voucher": number, "line": 1, "account": "6200"})
    journal = moved["data"]["number"]
    refused = _refuse(eng, owner, "reverse_expense", {"expense": number})
    assert refused["code"] == "moved_by_journal", refused
    assert journal in refused["text"], refused["text"]
    # Once the move is undone, the expense can be undone, and every account is back where it started.
    _play(eng, owner, "reverse_journal", {"journal": journal})
    _play(eng, owner, "reverse_expense", {"expense": number})
    for account in ("6100", "6200", "1100"):
        assert _balance(eng, account) == Decimal("0"), account

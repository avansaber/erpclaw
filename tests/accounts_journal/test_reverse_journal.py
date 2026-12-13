"""Undo a journal entry by its number, through the door on fresh made-up books."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_bank import tables as bank_tables
from erpclaw_core import db, door, setup
from erpclaw_core import models as m

TODAY = "2026-11-17"
CSV = "date,amount,description,reference\n2026-11-05,-45.50,Office supplies,SEED-9\n"


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Journal Undo Co", "currency": "USD",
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


def _journal(eng, owner):
    _, posted = _play(eng, owner, "record_journal", {"date": "2026-11-10", "memo": "Split the rent", "lines": [
        {"account": "6100", "debit": "300.00"}, {"account": "6200", "debit": "200.00"},
        {"account": "1100", "credit": "500.00"}]})
    return posted["data"]["number"]


def _lines(eng, voucher_type):
    le, p, a = m.ledger_entry, m.posting, m.account
    with eng.connect() as conn:
        rows = conn.execute(select(p.c.posting_date, a.c.number, le.c.debit, le.c.credit).join(
            le, le.c.posting_id == p.c.id).join(a, a.c.id == le.c.account_id).where(
            p.c.voucher_type == voucher_type).order_by(p.c.seq, le.c.line_no)).all()
    return [tuple(r) for r in rows]


def test_the_card_shows_the_mirror_dated_today_by_default(books):
    eng, owner = books
    number = _journal(eng, owner)
    card = door.act(eng, "reverse_journal", {"journal": number}, owner)
    assert card["kind"] == "card", card
    rows = {r["label"]: r["value"] for r in card["rows"]}
    assert rows["Journal"] == number
    assert rows["Dated"] == "10 Nov 2026"
    assert rows["Memo"] == "Split the rent"
    assert rows["Amount"] == "500.00 USD"
    assert rows["Reversal date"] == "17 Nov 2026"
    assert [b["text"] for b in card["books"]][:3] == [
        "6100 Rent: credit 300.00 USD", "6200 Electricity: credit 200.00 USD", "1100 Bank: debit 500.00 USD"]
    assert [f["field"] for f in card["filled_in"]] == ["date"]


def test_the_undo_posts_the_exact_mirror_of_every_line(books):
    eng, owner = books
    number = _journal(eng, owner)
    _, posted = _play(eng, owner, "reverse_journal", {"journal": number, "date": "2026-11-12"})
    assert posted["data"] == {"number": number, "amount": "500.00"}
    when = date(2026, 11, 12)
    assert _lines(eng, "journal:reversal") == [
        (when, "6100", Decimal("0.00"), Decimal("300.00")),
        (when, "6200", Decimal("0.00"), Decimal("200.00")),
        (when, "1100", Decimal("500.00"), Decimal("0.00"))]


def test_a_second_undo_is_refused(books):
    eng, owner = books
    number = _journal(eng, owner)
    _play(eng, owner, "reverse_journal", {"journal": number})
    refused = _refuse(eng, owner, "reverse_journal", {"journal": number})
    assert refused["code"] == "already_reversed", refused


def test_a_date_before_the_entry_is_refused(books):
    eng, owner = books
    number = _journal(eng, owner)
    refused = _refuse(eng, owner, "reverse_journal", {"journal": number, "date": "2026-11-09"})
    assert refused["code"] == "reversal_before_original", refused


def test_an_unknown_number_is_refused(books):
    eng, owner = books
    refused = _refuse(eng, owner, "reverse_journal", {"journal": "JE-2026-00099"})
    assert refused["code"] == "journal_unknown", refused


def test_an_expense_from_a_bank_line_undone_leaves_its_line_unmatched(books):
    eng, owner = books
    _play(eng, owner, "import_statement", {"account": "1100", "file_name": "november.csv", "content": CSV})
    _, posted = _play(eng, owner, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "expense", "to_account": "6300"})
    number = posted["data"]["number"]
    with eng.connect() as conn:
        assert conn.execute(select(bank_tables.statement_line.c.status)).scalar_one() == "matched"
    _play(eng, owner, "reverse_journal", {"journal": number})
    with eng.connect() as conn:
        assert conn.execute(select(bank_tables.statement_line.c.status)).scalar_one() == "unmatched"
        assert conn.execute(select(bank_tables.link)).first() is None

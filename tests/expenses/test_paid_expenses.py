"""Record a spend that is already paid, through the door on fresh made-up books."""
from __future__ import annotations

import sys
from decimal import Decimal

sys.path.insert(0, "tests")

import pytest
from sqlalchemy import select

from bookdiff import changes, snapshot
from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_core.payable_tables import supplier_payable

TODAY = "2026-11-17"
TOMORROW = "2026-11-18"


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Expense Test Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _add_cash(eng, owner):
    card = door.act(eng, "add_cash_account", {}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _rows(card):
    return {row["label"]: row for row in card["rows"]}


def _cash_account_id(eng):
    with eng.connect() as conn:
        return conn.execute(select(m.account.c.id).where(
            m.account.c.name == "Cash on Hand")).scalar_one()


def _cash_balance(eng, cash_id):
    with eng.connect() as conn:
        rows = conn.execute(select(
            m.ledger_entry.c.debit, m.ledger_entry.c.credit).where(
            m.ledger_entry.c.account_id == cash_id)).all()
    return sum((Decimal(d) - Decimal(c) for d, c in rows), Decimal(0))


def test_1_expense_paid_cash_posts_paid_now_pair(books):
    eng, owner = books
    _add_cash(eng, owner)
    before = snapshot(eng)
    card = door.act(eng, "record_expense", {
        "amount": "45.00", "account": "Office Supplies",
        "paid_from": "cash", "date": TODAY}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Record an expense"
    assert card["action"] == "record_expense"
    rows = _rows(card)
    assert rows["Amount"]["amounts"] == ["45.00"]
    assert "Office Supplies" in rows["Expense account"]["value"]
    assert "Cash on Hand" in rows["Paid from"]["value"]
    assert rows["Date"]["value"] == "17 Nov 2026"
    assert any("No supplier owes anything: this was paid at once." in r["value"] for r in card["rows"]), card["rows"]
    assert sorted(e["amount"] for e in card["books"]) == ["45.00", "45.00"]
    assert {e["text"] for e in card["books"]} == {"Office Supplies +45.00", "Cash on Hand -45.00"}
    diff = changes(before, snapshot(eng))
    assert set(diff) == {"approval"}, diff
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "EXP-2026-00001", "amount": "45.00"}
    assert posted["text"] == ("Recorded expense EXP-2026-00001: 45.00 USD for Office Supplies, "
                              "paid from Cash on Hand on 17 Nov 2026.")
    assert posted["amounts"] == [{"what": "amount", "of": "EXP-2026-00001",
                                  "value": "45.00", "currency": "USD"}]
    assert len(posted["ledger"]) == 1
    lines = posted["ledger"][0]["lines"]
    assert posted["ledger"][0]["voucher_type"] == "supplier_expense"
    assert posted["ledger"][0]["date"] == TODAY
    assert lines == [
        {"account": "6300", "name": "Office Supplies", "side": "debit",
         "amount": "45.00", "party": None},
        {"account": "1110", "name": "Cash on Hand", "side": "credit",
         "amount": "45.00", "party": None}]
    assert sorted(ln["amount"] for ln in lines) == sorted(e["amount"] for e in card["books"])
    with eng.connect() as conn:
        assert conn.execute(select(supplier_payable.c.id)).all() == []
        exp = conn.execute(select(m.metadata.tables["purchase_expense"]).where(
            m.metadata.tables["purchase_expense"].c.number == "EXP-2026-00001")).mappings().one()
        assert str(exp["amount"]) == "45.00"
        assert exp["spent_on"].isoformat() == TODAY


def test_2_default_bank_with_filled_in(books):
    eng, owner = books
    card = door.act(eng, "record_expense", {
        "amount": "60.00", "account": "Rent", "note": "fuel", "date": TODAY}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Paid from"]["value"] == "1100 Bank"
    assert rows["Note"]["value"] == "fuel"
    assert card["filled_in"] == [{
        "field": "paid_from", "value": "1100 Bank", "why": "only_one",
        "text": "1100 Bank: you did not name an account, and it is the only bank account."}]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"]["number"] == "EXP-2026-00001"
    lines = posted["ledger"][0]["lines"]
    assert [(ln["account"], ln["side"], ln["amount"], ln["party"]) for ln in lines] == [
        ("6100", "debit", "60.00", None), ("1100", "credit", "60.00", None)]


def test_3_refusals_change_nothing(books):
    eng, owner = books
    _add_cash(eng, owner)
    cases = [
        ({"amount": "0", "account": "Office Supplies",
          "paid_from": "1100 Bank", "date": TODAY}, "bad_amount"),
        ({"amount": "10.00", "account": "6000",
          "paid_from": "1100 Bank", "date": TODAY}, "account_not_expense"),
        ({"amount": "10.00", "account": "Office Supplies",
          "paid_from": "1100 Bank", "date": TOMORROW}, "future_date"),
        ({"amount": "10.00", "account": "Office Supplies",
          "paid_from": "No Such Account", "date": TODAY}, "account_unknown"),
    ]
    for fields, code in cases:
        before = snapshot(eng)
        out = door.act(eng, "record_expense", dict(fields), owner)
        assert out["kind"] == "refusal", out
        assert out["code"] == code, out
        assert changes(before, snapshot(eng)) == {}


def test_4_cash_balance_falls_by_45(books):
    eng, owner = books
    _add_cash(eng, owner)
    cash_id = _cash_account_id(eng)
    assert _cash_balance(eng, cash_id) == Decimal(0)
    card = door.act(eng, "record_expense", {
        "amount": "45.00", "account": "Office Supplies",
        "paid_from": "cash", "date": TODAY}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _cash_balance(eng, cash_id) == Decimal("-45.00")

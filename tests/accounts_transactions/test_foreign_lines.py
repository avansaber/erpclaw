"""`list_transactions` shows and adds books money, a foreign line's own figure named beside it.

The opening balance of an account comes from `ledger.balance`, which reads the functional columns; the lines,
the running balance and a party's opening must read the same columns, or a foreign line adds its euros onto a
dollar balance.
"""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

TODAY = "2026-11-15"
CUSTOMER = "Berlin Dental"
LATER = {"kind": "from_to", "start": "2026-11-06", "end": "2026-11-15"}


def _approve(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _books(monkeypatch, tmp_path, currency, rate):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    eng = empty_books()
    setup.create_own_books(eng)
    db.mark_demo(eng, db.EVAL_MARK)
    owner = door.person(eng)
    _approve(eng, owner, "set_up_company", {
        "name": "Foreign Lines Co", "currency": currency, "fiscal_year_start_month": 1, "date_order": "MDY",
        "time_zone": "UTC", "books_start": "2025-01-01"})
    _approve(eng, owner, "add_customer", {"name": CUSTOMER})
    _approve(eng, owner, "add_item", {"name": "Checkup", "price": "50"})
    _approve(eng, owner, "set_exchange_rate", {"currency": "EUR", "rate": rate, "date": "2026-11-05"})
    return eng, owner


def _invoice(eng, owner, monkeypatch, day, rate):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    _approve(eng, owner, "create_invoice", {
        "customer": CUSTOMER, "items": [{"item": "Checkup", "quantity": "1", "rate": rate}], "currency": "EUR"})
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)


@pytest.fixture
def books(monkeypatch, tmp_path):
    """USD books: 800.00 EUR invoiced on 5 Nov (868.00 USD), 100.00 EUR on 10 Nov (108.50 USD), at 1.085."""
    eng, owner = _books(monkeypatch, tmp_path, "USD", "1.085")
    try:
        _invoice(eng, owner, monkeypatch, "2026-11-05", "800.00")
        _invoice(eng, owner, monkeypatch, "2026-11-10", "100.00")
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def test_foreign_line_shows_and_adds_books_money(books):
    eng, owner = books
    out = door.act(eng, "list_transactions", {"account": "4100", "period": LATER}, owner)
    assert out["kind"] == "read", out
    assert out["data"]["opening"] == "-868.00"
    assert out["data"]["closing"] == "-976.50"
    [row] = out["data"]["rows"]
    assert (row["debit"], row["credit"], row["balance"]) == ("0.00", "108.50", "-976.50")
    assert (row["transaction_currency"], row["transaction_debit"], row["transaction_credit"]) == (
        "EUR", "0.00", "100.00")
    assert f"{row['voucher']} out 108.50 (100.00 EUR), balance -976.50." in out["text"], out["text"]
    assert "Opening -868.00." in out["text"] and "Closing -976.50." in out["text"]


def test_every_line_in_books_money_without_an_account(books):
    eng, owner = books
    out = door.act(eng, "list_transactions", {"period": LATER}, owner)
    assert out["kind"] == "read", out
    rows = out["data"]["rows"]
    assert [(r["debit"], r["credit"]) for r in rows] == [("108.50", "0.00"), ("0.00", "108.50")]
    assert out["data"]["closing"] == "0.00"


def test_party_opening_is_books_money(books):
    eng, owner = books
    out = door.act(eng, "list_transactions", {"account": "1200", "party": CUSTOMER, "period": LATER}, owner)
    assert out["kind"] == "read", out
    assert out["data"]["opening"] == "868.00"
    assert out["data"]["closing"] == "976.50"
    assert [(r["debit"], r["balance"]) for r in out["data"]["rows"]] == [("108.50", "976.50")]


@pytest.fixture
def yen_books(monkeypatch, tmp_path):
    """JPY books (no minor unit): 800.50 EUR invoiced on 5 Nov at 160, 128,080 JPY in the books."""
    eng, owner = _books(monkeypatch, tmp_path, "JPY", "160")
    try:
        _invoice(eng, owner, monkeypatch, "2026-11-05", "800.50")
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def test_zero_scale_books_show_the_books_amount_not_the_rounded_foreign_one(yen_books):
    eng, owner = yen_books
    out = door.act(eng, "list_transactions", {
        "account": "4100", "period": {"kind": "from_to", "start": "2026-11-01", "end": "2026-11-15"}}, owner)
    assert out["kind"] == "read", out
    [row] = out["data"]["rows"]
    assert (row["credit"], row["balance"]) == ("128080", "-128080")
    assert (row["transaction_currency"], row["transaction_credit"]) == ("EUR", "800.50")
    assert "out 128,080 (800.50 EUR), balance -128,080." in out["text"], out["text"]
    assert out["data"]["closing"] == "-128080"

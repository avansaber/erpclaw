"""Bills take the supplier's days, currency and hold, through the door."""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_purchases import tables as t

TODAY = "2026-11-15"
BILL_DATE = "2026-11-10"


@pytest.fixture
def books(monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Bill Days Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _rows(card):
    return {row["label"]: row for row in card["rows"]}


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _bill(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.purchase_bill).where(
            t.purchase_bill.c.number == number)).mappings().one())


def _lines(amount="250.00"):
    return [{"account": "Electricity", "amount": amount}]


def test_bill_due_date_follows_supplier_days(books):
    eng, owner = books
    _play(eng, owner, "add_supplier", {"name": "City Power", "payment_days": 30})
    card = door.act(eng, "record_bill", {
        "supplier": "City Power", "lines": _lines(), "date": BILL_DATE}, owner)
    assert card["kind"] == "card", card
    assert card["filled_in"] == [{
        "field": "due_date", "value": "2026-12-10", "why": "supplier_payment_days",
        "text": "2026-12-10: you did not send due_date, so bill date plus City Power's 30 payment days is used."}]
    assert _rows(card)["Due"]["value"] == "10 Dec 2026"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _bill(eng, "BILL-2026-00001")["due_date"] == date(2026, 12, 10)


def test_zero_day_supplier_bill_is_due_on_its_date(books):
    eng, owner = books
    _play(eng, owner, "add_supplier", {"name": "City Power", "payment_days": 0})
    card = door.act(eng, "record_bill", {
        "supplier": "City Power", "lines": _lines(), "date": BILL_DATE}, owner)
    assert card["kind"] == "card", card
    assert card["filled_in"][0]["why"] == "supplier_payment_days"
    assert _rows(card)["Due"]["value"] == "10 Nov 2026"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _bill(eng, "BILL-2026-00001")["due_date"] == date(2026, 11, 10)


def test_supplier_without_days_keeps_todays_pair(books):
    eng, owner = books
    _play(eng, owner, "add_supplier", {"name": "City Power"})
    card = door.act(eng, "record_bill", {
        "supplier": "City Power", "lines": _lines(), "date": BILL_DATE}, owner)
    assert card["kind"] == "card", card
    assert card["filled_in"] == [{
        "field": "due_date", "value": "2026-12-10", "why": "bill_plus_30",
        "text": "2026-12-10: you did not send due_date, so bill date plus 30 days is used."}]
    assert _rows(card)["Due"]["value"] == "10 Dec 2026"


def test_sent_due_date_before_bill_still_refuses(books):
    eng, owner = books
    _play(eng, owner, "add_supplier", {"name": "City Power", "payment_days": 30})
    out = door.act(eng, "record_bill", {
        "supplier": "City Power", "lines": _lines(), "date": BILL_DATE,
        "due_date": "2026-11-09"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "due_before_bill"


def test_bill_currency_follows_supplier(books):
    eng, owner = books
    _play(eng, owner, "add_supplier", {"name": "Euro Parts", "currency": "EUR"})
    _play(eng, owner, "set_exchange_rate",
          {"currency": "EUR", "rate": "1.085", "date": BILL_DATE})
    card = door.act(eng, "record_bill", {
        "supplier": "Euro Parts", "lines": _lines(), "date": BILL_DATE}, owner)
    assert card["kind"] == "card", card
    assert card["filled_in"] == [
        {"field": "due_date", "value": "2026-12-10", "why": "bill_plus_30",
         "text": "2026-12-10: you did not send due_date, so bill date plus 30 days is used."},
        {"field": "currency", "value": "EUR", "why": "supplier_currency",
         "text": "EUR: you did not send currency, so Euro Parts's currency is used."}]
    assert _rows(card)["Currency"]["value"] == "EUR"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _bill(eng, "BILL-2026-00001")["currency"] == "EUR"


def test_held_supplier_bill_refuses_until_release(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "add_supplier", {"name": "Acme"})
    _play(eng, owner, "change_supplier",
          {"supplier": "Acme", "on_hold": True, "hold_until": "2026-12-15"})
    out = door.act(eng, "record_bill", {
        "supplier": "Acme", "lines": _lines(), "date": BILL_DATE}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "supplier_blocked"
    assert out["text"] == "Acme is on hold until 15 Dec 2026, so no bill can be recorded."
    out = door.act(eng, "record_bill", {
        "supplier": "Acme", "lines": _lines(), "date": BILL_DATE, "submit": False}, owner)
    assert out["kind"] == "refusal" and out["code"] == "supplier_blocked", out
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-15")
    card = door.act(eng, "record_bill", {
        "supplier": "Acme", "lines": _lines(), "date": "2026-12-15"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"


def test_hold_without_date_refuses_with_short_text(books):
    eng, owner = books
    _play(eng, owner, "add_supplier", {"name": "Acme"})
    _play(eng, owner, "change_supplier", {"supplier": "Acme", "on_hold": True})
    out = door.act(eng, "record_bill", {
        "supplier": "Acme", "lines": _lines(), "date": BILL_DATE}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "supplier_blocked"
    assert out["text"] == "Acme is on hold, so no bill can be recorded."


def test_lifting_the_hold_lets_the_next_bill_through(books):
    eng, owner = books
    _play(eng, owner, "add_supplier", {"name": "Acme"})
    _play(eng, owner, "change_supplier",
          {"supplier": "Acme", "on_hold": True, "hold_until": "2026-12-15"})
    _play(eng, owner, "change_supplier", {"supplier": "Acme", "on_hold": False})
    _card, posted = _play(eng, owner, "record_bill", {
        "supplier": "Acme", "lines": _lines(), "date": BILL_DATE})
    assert posted["kind"] == "posted", posted


def test_worked_example_supplier_bill_and_read(books, monkeypatch):
    eng, owner = books
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-18")
    _play(eng, owner, "add_supplier", {
        "name": "Acme", "code": "SUP-0007", "currency": "EUR", "payment_days": 30,
        "tax_number": "DE-123"})
    _play(eng, owner, "set_supplier_bank", {
        "supplier": "Acme", "label": "main", "iban": "DE75512108001245126199",
        "bic": "BFSWDE33"})
    _play(eng, owner, "set_exchange_rate",
          {"currency": "EUR", "rate": "1.085", "date": "2026-11-18"})
    card = door.act(eng, "record_bill", {
        "supplier": "Acme", "lines": _lines("100.00"), "date": "2026-11-18"}, owner)
    assert card["kind"] == "card", card
    assert card["filled_in"] == [
        {"field": "due_date", "value": "2026-12-18", "why": "supplier_payment_days",
         "text": "2026-12-18: you did not send due_date, so bill date plus Acme's 30 payment days is used."},
        {"field": "currency", "value": "EUR", "why": "supplier_currency",
         "text": "EUR: you did not send currency, so Acme's currency is used."}]
    assert _rows(card)["Due"]["value"] == "18 Dec 2026"
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    stored = _bill(eng, "BILL-2026-00001")
    assert stored["due_date"] == date(2026, 12, 18) and stored["currency"] == "EUR"
    out = door.act(eng, "get_supplier", {"supplier": "Acme"}, owner)
    assert out["kind"] == "read", out
    assert "Acme (SUP-0007)" in out["text"]
    assert "Tax number: DE-123" in out["text"]
    assert "Currency: EUR" in out["text"]
    assert "Payment days: 30" in out["text"]
    assert "Bank main: IBAN DE75 5121 0800 1245 1261 99, BIC BFSWDE33" in out["text"]
    assert out["data"]["code"] == "SUP-0007"
    assert out["data"]["banks"] == [{"label": "main", "account_name": None, "account_number": None,
                                     "iban": "DE75 5121 0800 1245 1261 99", "bic": "BFSWDE33"}]

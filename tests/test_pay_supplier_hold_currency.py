"""pay_supplier with no currency sent: a bill on hold in another currency is no reason to refuse; the card names it.

Through door.act and door.approve on made-up books with the test mark. Every figure is this file's own.
"""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

SUPPLIER = "Granite Hauling Co"
TODAY = "2026-11-15"


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _bill(eng, owner, amount, day, **fields) -> str:
    posted = _play(eng, owner, "record_bill", {"supplier": SUPPLIER, "date": day, **fields,
                                               "lines": [{"account": "6300", "amount": amount}]})
    return posted["data"]["number"]


def _rows(card, label):
    return [row["value"] for row in card["rows"] if row["label"] == label]


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Lakeside Tools", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"})
        _play(eng, owner, "add_supplier", {"name": SUPPLIER})
        _play(eng, owner, "set_exchange_rate", {"currency": "EUR", "rate": "1.10", "date": "2026-11-01"})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


@pytest.fixture
def held_euro(books):
    """One bill in USD, and one in EUR that is on hold."""
    eng, owner = books
    euro = _bill(eng, owner, "900.00", "2026-11-02", currency="EUR")
    _play(eng, owner, "hold_bill", {"bill": euro})
    return eng, owner, _bill(eng, owner, "400.00", "2026-11-03"), euro


def test_a_payment_with_no_currency_ignores_a_bill_on_hold_in_another_currency(held_euro):
    eng, owner, home, euro = held_euro
    card = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "amount": "400.00", "pay_from": "1100"}, owner)
    assert card["kind"] == "card", card
    assert _rows(card, "On hold, in EUR") == [euro]
    assert _rows(card, f"Applied to {home}") == ["400.00 of 400.00 owed; 0.00 remains"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted


def test_the_same_payment_with_the_currency_sent_needs_no_such_row(held_euro):
    eng, owner, home, euro = held_euro
    card = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "amount": "400.00", "pay_from": "1100",
                                          "currency": "USD"}, owner)
    assert card["kind"] == "card", card
    assert _rows(card, "On hold, in EUR") == []


def test_a_named_bill_in_the_books_currency_pays_with_the_row_left_out(held_euro):
    eng, owner, home, euro = held_euro
    card = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "amount": "100.00", "pay_from": "1100",
                                          "bills": [home]}, owner)
    assert card["kind"] == "card", card
    assert _rows(card, "On hold, in EUR") == []


def test_a_bill_on_hold_in_the_payment_currency_adds_no_row(books):
    eng, owner = books
    _bill(eng, owner, "300.00", "2026-11-02")
    second = _bill(eng, owner, "200.00", "2026-11-03")
    _play(eng, owner, "hold_bill", {"bill": second})
    card = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "amount": "100.00", "pay_from": "1100"}, owner)
    assert card["kind"] == "card", card
    assert _rows(card, "On hold, in EUR") == [] and _rows(card, "On hold, in USD") == []
    assert _rows(card, f"Skipped {second}") == ["200.00"]


def test_bills_that_can_be_paid_in_two_currencies_still_refuse(books):
    eng, owner = books
    _bill(eng, owner, "400.00", "2026-11-03")
    _bill(eng, owner, "900.00", "2026-11-02", currency="EUR")
    refused = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "amount": "400.00", "pay_from": "1100"}, owner)
    assert (refused["kind"], refused["code"], refused["text"]) == (
        "refusal", "currency_mixed", "Pay bills in one currency at a time."), refused


def test_when_every_bill_is_on_hold_all_count_and_the_currency_refusal_stays(held_euro):
    eng, owner, home, euro = held_euro
    _play(eng, owner, "hold_bill", {"bill": home})
    refused = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "amount": "400.00", "pay_from": "1100"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "currency_mixed"), refused


def test_the_question_for_the_amount_names_no_currency_for_a_bill_on_hold(held_euro):
    eng, owner, home, euro = held_euro
    refused = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "pay_from": "1100"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "amount_missing"), refused
    assert refused["choices"] == [{"label": "All of it: 400.00 USD", "fields": {"amount": "400.00", "bills": [home]}}]
    card = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "pay_from": "1100",
                                          **refused["choices"][0]["fields"]}, owner)
    assert card["kind"] == "card", card

"""record_payment with an invoice and no customer lists that customer under filled_in.

Through door.act/door.approve on made-up books carrying the test mark.
"""
from __future__ import annotations

import pytest

from erpclaw_core import db, door, setup

from conftest import drop_everything, empty_books


def _play(eng, owner, action, fields, monkeypatch, day="2026-11-15"):
    """One approved card on the given business day; the tests fail otherwise."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


@pytest.fixture
def books(monkeypatch):
    """Made-up books with the test mark: Harbor Dental Supply in USD, Bright
    Dental, Cleaning at 90.00 (service). Today is 2026-11-15."""
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Harbor Dental Supply", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"},
              monkeypatch, "2025-01-01")
        _play(eng, owner, "add_customer", {"name": "Bright Dental"}, monkeypatch, "2025-01-01")
        _play(eng, owner, "add_item",
              {"name": "Cleaning", "price": "90.00", "unit": "each", "kind": "service"},
              monkeypatch, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
        assert door.books_marked(eng) is True
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _invoice(eng, owner, monkeypatch):
    """One submitted invoice for 180.00 (2 x Cleaning); returns its number."""
    _, posted = _play(eng, owner, "create_invoice",
                      {"customer": "Bright Dental",
                       "items": [{"item": "Cleaning", "quantity": "2"}]},
                      monkeypatch)
    assert posted["data"]["total"] == "180.00"
    return posted["data"]["number"]


def _filled(card):
    return [(entry["field"], entry["value"]) for entry in card["filled_in"]]


def _ledger_lines(posted):
    return [line for posting in posted["ledger"] for line in posting["lines"]]


def _rows(card):
    return {row["label"]: row["value"] for row in card["rows"]}


def test_invoice_without_customer_lists_customer_filled_in(books, monkeypatch):
    eng, owner = books
    number = _invoice(eng, owner, monkeypatch)
    card = door.act(eng, "record_payment", {"amount": "180.00", "invoice": number}, owner)
    assert card["kind"] == "card", card
    assert ("customer", "Bright Dental") in _filled(card)
    entry = next(e for e in card["filled_in"] if e["field"] == "customer")
    assert entry["why"] == "from_invoice"
    assert number in entry["text"] and "Bright Dental" in entry["text"]
    assert _rows(card)["Customer"] == "Bright Dental"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert [(ln["account"], ln["side"], ln["amount"], ln["party"])
            for ln in _ledger_lines(posted)] == [
        ("1100", "debit", "180.00", None),
        ("1200", "credit", "180.00", "Bright Dental"),
    ]


def test_invoice_with_customer_sent_lists_no_customer_entry(books, monkeypatch):
    eng, owner = books
    number = _invoice(eng, owner, monkeypatch)
    card = door.act(eng, "record_payment",
                    {"customer": "Bright Dental", "amount": "180.00", "invoice": number},
                    owner)
    assert card["kind"] == "card", card
    assert "customer" not in [field for field, _ in _filled(card)]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert [(ln["account"], ln["side"], ln["amount"], ln["party"])
            for ln in _ledger_lines(posted)] == [
        ("1100", "debit", "180.00", None),
        ("1200", "credit", "180.00", "Bright Dental"),
    ]


def test_posting_is_same_with_and_without_customer(books, monkeypatch):
    eng, owner = books
    first = _invoice(eng, owner, monkeypatch)
    second = _invoice(eng, owner, monkeypatch)
    without = door.act(eng, "record_payment", {"amount": "180.00", "invoice": first}, owner)
    assert without["kind"] == "card", without
    assert ("customer", "Bright Dental") in _filled(without)
    posted_without = door.approve(eng, without["card_id"], without["digest"], owner)
    assert posted_without["kind"] == "posted", posted_without
    with_customer = door.act(eng, "record_payment",
                             {"customer": "Bright Dental", "amount": "180.00",
                              "invoice": second},
                             owner)
    assert with_customer["kind"] == "card", with_customer
    assert "customer" not in [field for field, _ in _filled(with_customer)]
    posted_with = door.approve(eng, with_customer["card_id"], with_customer["digest"], owner)
    assert posted_with["kind"] == "posted", posted_with
    assert posted_with["data"]["amount"] == posted_without["data"]["amount"] == "180.00"
    assert [(ln["account"], ln["side"], ln["amount"], ln["party"])
            for ln in _ledger_lines(posted_with)] == [
        (ln["account"], ln["side"], ln["amount"], ln["party"])
        for ln in _ledger_lines(posted_without)]
    assert [b["amount"] for b in with_customer["books"]] == [
        b["amount"] for b in without["books"]]
    assert _rows(with_customer)["Amount received"] == _rows(without)["Amount received"]

"""Invoice list totals sum every match, and a year-1 payment refuses.

list_invoices keeps the first 50 rows for display but its head-line totals
must sum every row that matches the filter, not only the rows shown. With 51
open invoices of 100.00 each, the totals are 5,100.00 (not 5,000.00) while the
display still shows the first 50.

record_payment dated in the first week of year 1 must refuse with no_period
(the books start later), not raise OverflowError in the duplicate window.
"""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup


def _play(eng, owner, action, fields, monkeypatch, day="2026-11-15"):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


@pytest.fixture
def books(monkeypatch):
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
              {"name": "Widget", "price": "100.00", "unit": "each", "kind": "service"},
              monkeypatch, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
        assert door.books_marked(eng) is True
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _invoice(eng, owner, monkeypatch):
    _, posted = _play(eng, owner, "create_invoice",
                      {"customer": "Bright Dental",
                       "items": [{"item": "Widget", "quantity": "1"}]},
                      monkeypatch)
    return posted["data"]["number"]


def test_list_invoices_totals_sum_every_match_not_only_shown(books, monkeypatch):
    eng, owner = books
    for _ in range(51):
        _invoice(eng, owner, monkeypatch)
    out = door.act(eng, "list_invoices", {"status": "open"}, owner)
    assert out["kind"] == "read", out
    # Full sum over all 51 matches, not the first 50 only.
    assert "Submitted invoices total 5,100.00 USD, still to collect 5,100.00 USD" in out["text"], out
    # Display still keeps the first 50 rows.
    assert "(first 50 shown; ask for one customer to narrow it)" in out["text"], out
    assert out["data"]["count"] == 50, out
    shown_lines = [ln for ln in out["text"].splitlines() if "INV-2026-" in ln]
    assert len(shown_lines) == 50, out


def test_record_payment_in_first_week_of_year_1_refuses_no_period(books):
    eng, owner = books
    out = door.act(eng, "record_payment",
                   {"customer": "Bright Dental", "amount": "10.00", "date": "0001-01-03"},
                   owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "no_period", out
    assert "0001-01-03" in out["text"], out

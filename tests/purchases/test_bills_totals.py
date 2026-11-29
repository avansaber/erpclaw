"""list_bills totals sum every match, not only the rows shown.

With 51 open bills of 100.00 each, the head-line totals are 5,100.00 (not
5,000.00) while the display still shows the first 50 rows.
"""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

TODAY = "2026-11-17"
SUPPLIER = "City Power"
BILL_DATE = "2026-11-10"
DUE_DATE = "2026-12-10"


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Bill Test Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        card = door.act(eng, "add_supplier", {"name": SUPPLIER}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _record(eng, owner):
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "100.00"}],
        "date": BILL_DATE, "due_date": DUE_DATE, "submit": True}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted["data"]["number"]


def test_list_bills_totals_sum_every_match_not_only_shown(books):
    eng, owner = books
    for _ in range(51):
        _record(eng, owner)
    out = door.act(eng, "list_bills", {"status": "open"}, owner)
    assert out["kind"] == "read", out
    assert "Submitted bills total 5,100.00 USD, still owed 5,100.00 USD" in out["text"], out
    assert "(first 50 shown; ask for one supplier to narrow it)" in out["text"], out
    assert out["data"]["count"] == 50, out
    shown_lines = [ln for ln in out["text"].splitlines() if "BILL-2026-" in ln]
    assert len(shown_lines) == 50, out

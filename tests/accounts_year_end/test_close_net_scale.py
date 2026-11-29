"""The result of `close_year` spells a net of zero at the books scale.

A close that carries nothing reports `net` zero in its data. An amount in data is the one stored spelling at
the books currency's scale (`money.canonical`), as the nonzero net already is: "0.00" on USD books, "0" on JPY
books (no minor unit).
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door
from erpclaw_core.money import canonical
from erpclaw_core.setup import create_company

from year_end_books import COMPANY, close_direct, lock, post


@pytest.fixture
def yen_books():
    eng = empty_books()
    try:
        create_company(eng, COMPANY, currency="JPY")  # fiscal years 2025-2027, plugins on
        db.mark_demo(eng, db.EVAL_MARK)
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


def _close(books, year: int) -> dict:
    owner = door.person(books)
    card = door.act(books, "close_year", {"year": year}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def test_quiet_year_on_yen_books_reports_net_zero_at_the_yen_scale(yen_books):
    lock(yen_books, date(2025, 12, 31))
    close_direct(yen_books, 2025)
    lock(yen_books, date(2026, 12, 31))
    posted = _close(yen_books, 2026)
    assert posted["text"] == "Closed fiscal year 2026. No profit or loss; nothing was carried to 3100 Retained Earnings."
    assert posted["data"] == {"year": 2026, "net": "0"}
    assert posted["data"]["net"] == canonical(Decimal(0), "JPY")
    assert posted["ledger"] == []


def test_year_with_a_profit_on_yen_books_keeps_its_spelling(yen_books):
    post(yen_books, date(2026, 3, 10), "1100", "4100", "50000")
    post(yen_books, date(2026, 6, 5), "6100", "1100", "30000")
    lock(yen_books, date(2025, 12, 31))
    close_direct(yen_books, 2025)
    lock(yen_books, date(2026, 12, 31))
    posted = _close(yen_books, 2026)
    assert posted["data"] == {"year": 2026, "net": "20000"}

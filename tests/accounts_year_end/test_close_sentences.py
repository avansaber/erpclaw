"""The close-year refusal sentences live once, in the ledger; the close preview refuses with them.

The ledger's `close_year` and the year-end gates refuse with the same code and the same sentence, so the
preview never tells the owner something the close would not.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import func, select

from erpclaw_core import door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import Refusal

from year_end_books import books, close_direct, delete_year, lock, owner, trading_2026, year_row  # noqa: F401

GATES = (Path(__file__).resolve().parents[2] / "plugins" / "erpclaw-year-end" / "src" / "erpclaw_year_end"
         / "gates.py")

SENTENCES = {
    "NO_YEAR": "That fiscal year is not in this company's books.",
    "EARLIER_YEAR_OPEN": "An earlier fiscal year is still open; years close in order.",
    "NO_NEXT_YEAR": "Create the next fiscal year first; it is where the year carries forward.",
    "RETAINED_EARNINGS_NONE": "The company needs exactly one retained earnings account to close a year.",
    "RETAINED_EARNINGS_BAD": "The retained earnings account must be an equity account, not a group and not frozen.",
    "CHAIN_BROKEN": "The books' chain does not verify; a year is not closed on books that fail it.",
    "TRIAL_BALANCE": "The trial balance does not balance; a year is not closed on it.",
}


def test_close_refusals_come_from_the_core_sentences():
    """Test 13: the seven sentences and the two dated forms, word for word as the gates held them."""
    from erpclaw_year_end import gates

    for name, sentence in SENTENCES.items():
        assert getattr(ledger, name) == sentence, name
        assert getattr(gates, name) is getattr(ledger, name), name
    assert ledger.year_closed_words(2025) == "Fiscal year 2025 is already closed."
    assert ledger.periods_not_locked_words(date(2026, 1, 1), "open") == (
        "Lock every period of the year first: the period starting 01 Jan 2026 is open.")
    assert ledger.periods_not_locked_words(date(2026, 3, 1), "closed") == (
        "Lock every period of the year first: the period starting 01 Mar 2026 is closed.")
    assert gates.STOCK_OFF.startswith("Cannot check the stock value")


def _counts(eng) -> tuple[int, int]:
    with eng.connect() as conn:
        return (conn.execute(select(func.count()).select_from(m.posting)).scalar_one(),
                conn.execute(select(func.count()).select_from(m.audit_log)).scalar_one())


def _close_refusal(eng, label: int) -> Refusal:
    with pytest.raises(Refusal) as caught:
        close_direct(eng, label)
    return caught.value


def test_preview_and_close_refuse_alike(books, owner):
    """Test 14 (guard): an earlier year still open, then the year already closed, then a year with no next year:
    the close card and the ledger's close refuse with one code and one sentence, and nothing is written."""
    trading_2026(books)
    before = _counts(books)
    preview = door.act(books, "close_year", {"year": 2026}, owner)
    direct = _close_refusal(books, 2026)
    assert (preview["kind"], preview["code"], preview["text"]) == (
        "refusal", "earlier_year_open", SENTENCES["EARLIER_YEAR_OPEN"]), preview
    assert (direct.code, str(direct)) == ("earlier_year_open", SENTENCES["EARLIER_YEAR_OPEN"])
    assert _counts(books) == before
    assert year_row(books, 2026)["status"] == year_row(books, 2025)["status"] == "open"

    lock(books, date(2025, 12, 31))
    preview = door.act(books, "close_year", {"year": 2026}, owner)
    direct = _close_refusal(books, 2026)
    assert (preview["code"], preview["text"]) == ("earlier_year_open", SENTENCES["EARLIER_YEAR_OPEN"]), preview
    assert (direct.code, str(direct)) == ("earlier_year_open", SENTENCES["EARLIER_YEAR_OPEN"])
    close_direct(books, 2025)
    words = "Lock every period of the year first: the period starting 01 Jan 2026 is open."
    preview = door.act(books, "close_year", {"year": 2026}, owner)
    direct = _close_refusal(books, 2026)
    assert (preview["code"], preview["text"]) == ("periods_not_locked", words), preview
    assert (direct.code, str(direct)) == ("periods_not_locked", words)

    preview = door.act(books, "close_year", {"year": 2025}, owner)
    direct = _close_refusal(books, 2025)
    assert (preview["code"], preview["text"]) == ("year_closed", "Fiscal year 2025 is already closed."), preview
    assert (direct.code, str(direct)) == ("year_closed", "Fiscal year 2025 is already closed.")

    lock(books, date(2026, 12, 31))
    delete_year(books, 2027)
    before = _counts(books)
    preview = door.act(books, "close_year", {"year": 2026}, owner)
    direct = _close_refusal(books, 2026)
    assert (preview["code"], preview["text"]) == ("no_next_year", SENTENCES["NO_NEXT_YEAR"]), preview
    assert (direct.code, str(direct), direct.data.get("next_action")) == (
        "no_next_year", SENTENCES["NO_NEXT_YEAR"], "open_fiscal_year")
    assert _counts(books) == before
    assert year_row(books, 2026)["status"] == "open"


def test_no_close_sentence_copy_left_in_the_gates():
    """Test 15: the gates hold none of the close sentences as their own text."""
    text = GATES.read_text()
    for name, sentence in SENTENCES.items():
        assert sentence not in text, name
    assert "is already closed." not in text
    assert "Lock every period of the year first" not in text

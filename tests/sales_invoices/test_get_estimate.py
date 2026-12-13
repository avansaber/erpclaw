"""Read one estimate with its lines, through the door.

An estimate with two lines reads back with its header, lines, total, status
and valid-till date; a number tail finds it; an unknown number refuses with
the numbers as choices (rule 8); the read writes nothing.
"""
from __future__ import annotations

import pytest

from erpclaw_core import db, door, setup

from bookdiff import assert_changes, snapshot
from conftest import drop_everything, empty_books


def _play(eng, owner, action, fields, monkeypatch, day="2026-11-17"):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def books(monkeypatch):
    """Stark Manufacturing in USD, Bright Dental, refit at 2000.00 and Copper Wire
    at 28.00 (services). Today is 2026-11-17."""
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Stark Manufacturing", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"},
              monkeypatch, "2025-01-01")
        _play(eng, owner, "add_customer", {"name": "Bright Dental"}, monkeypatch, "2025-01-01")
        for name, price in (("refit", "2000.00"), ("Copper Wire", "28.00")):
            _play(eng, owner, "add_item",
                  {"name": name, "price": price, "unit": "each", "kind": "service"},
                  monkeypatch, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-17")
        assert door.books_marked(eng) is True
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _two_lines(eng, owner, monkeypatch):
    return _play(eng, owner, "create_estimate",
                 {"customer": "Bright Dental",
                  "items": [{"item": "refit", "quantity": "1"},
                            {"item": "Copper Wire", "quantity": "2"}]},
                 monkeypatch)["data"]["number"]


def test_two_lines_read_back_with_header_lines_total_status_and_valid_till(books, monkeypatch):
    eng, owner = books
    number = _two_lines(eng, owner, monkeypatch)
    assert number == "EST-2026-00001"
    out = door.act(eng, "get_estimate", {"estimate": number}, owner)
    assert out["kind"] == "read", out
    assert out["action"] == "get_estimate"
    assert out["fields"] == {"estimate": number}
    data = out["data"]
    assert data["number"] == number
    assert data["customer"] == "Bright Dental"
    assert data["posting_date"] == "2026-11-17"
    assert data["valid_till"] == "2026-12-17"
    assert data["status"] == "open"
    assert data["total"] == "2056.00"
    assert [(ln["item"], ln["quantity"], ln["rate"], ln["amount"]) for ln in data["lines"]] == [
        ("refit", "1", "2000.00", "2000.00"),
        ("Copper Wire", "2", "28.00", "56.00")]
    text = out["text"]
    assert number in text and "Bright Dental" in text, text
    assert "1 x refit @ 2,000.00 = 2,000.00" in text, text
    assert "2 x Copper Wire @ 28.00 = 56.00" in text, text
    assert "2,056.00 USD" in text, text
    assert "open" in text, text
    assert "17 Dec 2026" in text, text
    assert out["amounts"] == [{"what": "total", "of": number, "value": "2056.00",
                               "currency": "USD"}]
    assert out["source"] is None


def test_number_tail_finds_it(books, monkeypatch):
    eng, owner = books
    number = _two_lines(eng, owner, monkeypatch)
    for said in ("00001", "1", number.lower()):
        out = door.act(eng, "get_estimate", {"estimate": said}, owner)
        assert out["kind"] == "read", (said, out)
        assert out["data"]["number"] == number, (said, out)
        assert out["data"]["total"] == "2056.00"


def test_unknown_number_gives_choices(books, monkeypatch):
    eng, owner = books
    number = _two_lines(eng, owner, monkeypatch)
    refused = door.act(eng, "get_estimate", {"estimate": "EST-2026-99999"}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "estimate_unknown", refused
    assert refused["field"] == "estimate", refused
    assert refused["choices"] == [{"label": number, "fields": {"estimate": number}}], refused
    assert number not in refused["text"] or "can't find" in refused["text"], refused


def test_read_writes_nothing(books, monkeypatch):
    eng, owner = books
    number = _two_lines(eng, owner, monkeypatch)
    before = snapshot(eng)
    out = door.act(eng, "get_estimate", {"estimate": number}, owner)
    assert out["kind"] == "read", out
    assert_changes(before, snapshot(eng), {})

"""create_estimate lines take a rate as create_invoice lines do, the quote uses
it, and list_estimates rows carry their lines so a change can send the full list."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import db, door, setup
from erpclaw_sales_quotes import tables as q

from conftest import drop_everything, empty_books


def _play(eng, owner, action, fields, day, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def books(monkeypatch):
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Stark Manufacturing", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"},
              "2025-01-01", monkeypatch)
        _play(eng, owner, "add_customer", {"name": "Bright Dental"}, "2025-01-01", monkeypatch)
        _play(eng, owner, "add_item",
              {"name": "refit", "price": "2000.00", "unit": "each", "kind": "service"},
              "2025-01-01", monkeypatch)
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-17")
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _stored_lines(eng, number):
    with eng.connect() as conn:
        est = conn.execute(select(q.estimate).where(q.estimate.c.number == number)).mappings().one()
        lines = conn.execute(select(q.estimate_line).where(
            q.estimate_line.c.estimate_id == est["id"]).order_by(q.estimate_line.c.line_no)
        ).mappings().all()
    return est, [dict(r) for r in lines]


def test_create_estimate_uses_the_stated_rate(books, monkeypatch):
    eng, owner = books
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-17")
    card = door.act(eng, "create_estimate",
                    {"customer": "Bright Dental",
                     "items": [{"item": "refit", "quantity": "1", "rate": "1500.00"}]}, owner)
    assert card["kind"] == "card", card
    items = [row["value"] for row in card["rows"] if row["label"] == "Item"]
    assert items == ["1 x refit @ 1,500.00 = 1,500.00"], items
    assert [row for row in card["rows"] if row["label"] == "Total"][0]["amounts"] == ["1500.00"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "EST-2026-00001", "total": "1500.00"}
    _, lines = _stored_lines(eng, "EST-2026-00001")
    assert [(str(ln["rate"]), str(ln["amount"]), str(ln["quantity"])) for ln in lines] == [
        ("1500.00", "1500.00", "1")]


def test_create_estimate_without_rate_keeps_the_list_rate(books, monkeypatch):
    eng, owner = books
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-17")
    card = door.act(eng, "create_estimate",
                    {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}]},
                    owner)
    assert card["kind"] == "card", card
    assert [row for row in card["rows"] if row["label"] == "Total"][0]["amounts"] == ["2000.00"]


def test_zero_rate_is_refused(books, monkeypatch):
    eng, owner = books
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-17")
    out = door.act(eng, "create_estimate",
                   {"customer": "Bright Dental",
                    "items": [{"item": "refit", "quantity": "1", "rate": "0"}]}, owner)
    assert out["kind"] == "refusal" and out["code"] == "invalid_field", out


def test_list_estimates_rows_carry_their_lines(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "create_estimate",
          {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "2", "rate": "1500.00"}]},
          "2026-11-17", monkeypatch)
    listed = door.act(eng, "list_estimates", {"status": "open"}, owner)
    assert listed["kind"] == "read", listed
    (row,) = listed["data"]["rows"]
    assert row["number"] == "EST-2026-00001" and row["total"] == "3000.00"
    assert row["lines"] == [{"item": "refit", "quantity": "2", "rate": "1500.00", "amount": "3000.00"}]


def test_change_estimate_uses_the_stated_rate(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "create_estimate",
          {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}]},
          "2026-11-17", monkeypatch)
    card = door.act(eng, "change_estimate",
                    {"estimate": "EST-2026-00001",
                     "items": [{"item": "refit", "quantity": "1", "rate": "1800.00"}]}, owner)
    assert card["kind"] == "card", card
    assert [row for row in card["rows"] if row["label"] == "Total"][0]["amounts"] == ["1800.00"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted" and posted["data"]["total"] == "1800.00", posted

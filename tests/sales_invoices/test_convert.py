"""Turn an accepted quote into an invoice. Through the door on fresh made-up books."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_sales import tables as t
from erpclaw_sales_quotes import tables as q

from conftest import drop_everything, empty_books

D = Decimal


def _play(eng, owner, action, fields, day, monkeypatch):
    """One approved card on the given business day."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def books(monkeypatch):
    """Stark Manufacturing in USD, two customers, two service items (refit at 2000.00, Copper Wire at 28.00).
    Today is 2026-11-17."""
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Stark Manufacturing", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"},
              "2025-01-01", monkeypatch)
        for name in ("Bright Dental", "Hooli"):
            _play(eng, owner, "add_customer", {"name": name}, "2025-01-01", monkeypatch)
        for name, price in (("refit", "2000.00"), ("Copper Wire", "28.00")):
            _play(eng, owner, "add_item",
                  {"name": name, "price": price, "unit": "each", "kind": "service"},
                  "2025-01-01", monkeypatch)
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-17")
        assert door.books_marked(eng) is True
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _rows(card):
    return [(row["label"], row["value"]) for row in card["rows"]]


def _estimate(eng, number):
    with eng.connect() as conn:
        return conn.execute(select(q.estimate).where(
            q.estimate.c.number == number)).mappings().first()


def _invoice(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(
            t.invoice.c.number == number)).mappings().one())


def _invoice_by_id(eng, inv_id):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(
            t.invoice.c.id == inv_id)).mappings().one())


def _invoice_lines(eng, inv_id):
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.invoice_line).where(
            t.invoice_line.c.invoice_id == inv_id).order_by(
            t.invoice_line.c.line_no)).mappings()]


def _posting_lines(eng, voucher_type, voucher_id):
    le, p, a, party = m.ledger_entry, m.posting, m.account, m.party
    with eng.connect() as conn:
        rows = conn.execute(select(a.c.number, le.c.debit, le.c.credit, party.c.name)
                            .join(p, p.c.id == le.c.posting_id)
                            .join(a, a.c.id == le.c.account_id)
                            .outerjoin(party, party.c.id == le.c.party_id)
                            .where(p.c.voucher_type == voucher_type,
                                   p.c.voucher_id == voucher_id)
                            .order_by(le.c.line_no)).all()
    return [(r.number, "debit" if r.debit else "credit",
             r.debit or r.credit, r.name) for r in rows]


def _postings_for(eng, voucher_type, voucher_id):
    with eng.connect() as conn:
        return conn.execute(select(m.posting.c.id).where(
            m.posting.c.voucher_type == voucher_type,
            m.posting.c.voucher_id == voucher_id)).all()


# 1. convert the worked example submitted
def test_convert_submitted_posts_and_orders_quote(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "create_estimate",
          {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}]},
          "2026-11-17", monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-20")
    card = door.act(eng, "convert_estimate",
                    {"estimate": "EST-2026-00001"}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Convert a quote to an invoice"
    assert ("Quote", "EST-2026-00001") in _rows(card)
    assert ("Customer", "Bright Dental") in _rows(card)
    assert ("Item", "1 x refit @ 2,000.00 = 2,000.00") in _rows(card)
    assert ("Total", "2,000.00 USD") in _rows(card)
    assert ("Date", "20 Nov 2026") in _rows(card)
    assert ("Due", "20 Dec 2026") in _rows(card)
    assert "business_date" not in card
    books_text = [b["text"] for b in card["books"]]
    assert books_text == ["Accounts Receivable (Bright Dental) +2,000.00",
                          "Sales +2,000.00"]
    assert [b["amount"] for b in card["books"]] == ["2000.00", "2000.00"]

    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    inv_number = posted["data"]["number"]
    assert posted["data"] == {"number": inv_number, "total": "2000.00"}
    assert posted["text"] == (f"Converted quote EST-2026-00001 to invoice {inv_number} "
                              "for Bright Dental: 2,000.00 USD, due 20 Dec 2026.")
    assert posted["amounts"] == [{"what": "total", "of": inv_number,
                                  "value": "2000.00", "currency": "USD"}]
    assert len(posted["ledger"]) == 1
    entry = posted["ledger"][0]
    assert (entry["date"], entry["voucher_type"]) == ("2026-11-20", "sales_invoice")
    assert [(ln["account"], ln["side"], ln["amount"], ln["party"]) for ln in entry["lines"]] == [
        ("1200", "debit", "2000.00", "Bright Dental"),
        ("4100", "credit", "2000.00", None)]

    inv = _invoice(eng, inv_number)
    assert (inv["total"], inv["outstanding"], inv["status"]) == (
        D("2000.00"), D("2000.00"), "submitted")
    assert (inv["posting_date"], inv["due_date"]) == (date(2026, 11, 20), date(2026, 12, 20))
    (line,) = _invoice_lines(eng, inv["id"])
    assert (line["quantity"], line["rate"], line["amount"]) == (
        D("1"), D("2000.00"), D("2000.00"))
    assert _posting_lines(eng, "sales_invoice", inv["id"]) == [
        ("1200", "debit", D("2000.00"), "Bright Dental"),
        ("4100", "credit", D("2000.00"), None)]

    est = _estimate(eng, "EST-2026-00001")
    assert (est["status"], est["converted_invoice_id"]) == ("ordered", inv["id"])


# 2. convert with submit:false saves a draft and still orders the quote
def test_convert_draft_posts_nothing_and_orders_quote(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "create_estimate",
          {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}]},
          "2026-11-17", monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-20")
    card = door.act(eng, "convert_estimate",
                    {"estimate": "EST-2026-00001", "submit": False}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Convert a quote to an invoice"
    assert card["books"] == [{"text": "Nothing posts to the books until the draft is submitted.",
                              "amount": None}]
    assert ("Total", "2,000.00 USD") in _rows(card)

    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    inv_number = posted["data"]["number"]
    assert posted["data"] == {"number": inv_number, "total": "2000.00"}
    assert "draft invoice" in posted["text"]
    assert posted["ledger"] == []

    inv = _invoice(eng, inv_number)
    assert (inv["total"], inv["outstanding"], inv["status"]) == (
        D("2000.00"), D("0.00"), "draft")
    assert _postings_for(eng, "sales_invoice", inv["id"]) == []

    est = _estimate(eng, "EST-2026-00001")
    assert (est["status"], est["converted_invoice_id"]) == ("ordered", inv["id"])


# 3. a Lost quote and an expired quote are refused
def test_lost_and_expired_quotes_are_refused(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "create_estimate",
          {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}]},
          "2026-11-17", monkeypatch)
    _play(eng, owner, "change_estimate",
          {"estimate": "EST-2026-00001", "status": "lost"},
          "2026-11-17", monkeypatch)
    refused = door.act(eng, "convert_estimate",
                       {"estimate": "EST-2026-00001"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "estimate_lost")
    assert refused["text"] == "Cannot convert a Lost quote."

    _play(eng, owner, "create_estimate",
          {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}],
           "valid_days": 1},
          "2026-11-16", monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-18")
    refused = door.act(eng, "convert_estimate",
                       {"estimate": "EST-2026-00002"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "estimate_expired")
    assert refused["text"] == "Validity period of this quote has ended."

    refused = door.act(eng, "convert_estimate",
                       {"estimate": "EST-2026-00007"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "estimate_unknown")


# 4. converting twice names the first invoice
def test_converting_twice_is_refused_with_first_invoice(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "create_estimate",
          {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}]},
          "2026-11-17", monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-20")
    card = door.act(eng, "convert_estimate",
                    {"estimate": "EST-2026-00001"}, owner)
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    inv_number = posted["data"]["number"]

    refused = door.act(eng, "convert_estimate",
                       {"estimate": "EST-2026-00001"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "estimate_ordered")
    assert refused["text"] == f"Already converted to {inv_number}."


# 5. quoted rates are frozen when the list moves
def test_quoted_rate_is_frozen_after_list_move(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "create_estimate",
          {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}]},
          "2026-11-17", monkeypatch)
    with eng.begin() as conn:
        conn.execute(m.item.update().where(m.item.c.name == "refit").values(
            standard_rate=D("2100.00")))
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-20")
    card = door.act(eng, "convert_estimate",
                    {"estimate": "EST-2026-00001"}, owner)
    assert card["kind"] == "card", card
    assert ("Item", "1 x refit @ 2,000.00 = 2,000.00") in _rows(card)
    assert ("Total", "2,000.00 USD") in _rows(card)
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["data"]["total"] == "2000.00"
    inv = _invoice(eng, posted["data"]["number"])
    assert inv["total"] == D("2000.00")
    (line,) = _invoice_lines(eng, inv["id"])
    assert (line["rate"], line["amount"]) == (D("2000.00"), D("2000.00"))
    assert _posting_lines(eng, "sales_invoice", inv["id"]) == [
        ("1200", "debit", D("2000.00"), "Bright Dental"),
        ("4100", "credit", D("2000.00"), None)]


# a changed quote supersedes the card
def test_changed_quote_supersedes_convert_card(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "create_estimate",
          {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}]},
          "2026-11-17", monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-20")
    card = door.act(eng, "convert_estimate",
                    {"estimate": "EST-2026-00001"}, owner)
    assert ("Total", "2,000.00 USD") in _rows(card)
    _play(eng, owner, "change_estimate",
          {"estimate": "EST-2026-00001",
           "items": [{"item": "refit", "quantity": "1"},
                     {"item": "Copper Wire", "quantity": "2"}]},
          "2026-11-20", monkeypatch)
    fresh = door.approve(eng, card["card_id"], card["digest"], owner)
    assert fresh["kind"] == "card" and fresh["replaces"] is True, fresh
    assert ("Total", "2,056.00 USD") in _rows(fresh)
    posted = door.approve(eng, fresh["card_id"], fresh["digest"], owner)
    assert posted["data"] == {"number": posted["data"]["number"], "total": "2056.00"}

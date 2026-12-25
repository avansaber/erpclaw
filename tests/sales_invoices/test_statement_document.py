"""Customer statements and invoice documents, through the door.

Two reads, no posting. The statement shows opening, dated rows, totals and
closing for one customer. The document shows one invoice or credit note as
text or self-contained html, deterministic from stored rows.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import db, door, setup
from erpclaw_sales import NO_TAX_NOTICE
from erpclaw_sales import tables as t

from conftest import drop_everything, empty_books


def _play(eng, owner, action, fields, monkeypatch, day="2026-11-15"):
    """One approved card on the given business day; the tests fail otherwise."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _read(eng, owner, action, fields, monkeypatch, day="2026-11-15"):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    out = door.act(eng, action, dict(fields), owner)
    assert out["kind"] == "read", out
    return out


def _refuse(eng, owner, action, fields, monkeypatch, day="2026-11-15"):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    refused = door.act(eng, action, dict(fields), owner)
    assert refused["kind"] == "refusal", refused
    return refused


@pytest.fixture
def books(monkeypatch):
    """Made-up books with the test mark: Harbor Dental Supply in USD, Bright
    Dental, Cleaning at 90.00 and Filling at 100.00 (services). Today is
    2026-11-15."""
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
        for name, price in (("Cleaning", "90.00"), ("Filling", "100.00")):
            _play(eng, owner, "add_item",
                  {"name": name, "price": price, "unit": "each", "kind": "service"},
                  monkeypatch, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
        assert door.books_marked(eng) is True
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


# --- 1. the statement example ------------------------------------------------------

def test_statement_example_opening_rows_totals_closing(books, monkeypatch):
    eng, owner = books
    # Opening 500.00: 5 x Filling at 100.00 in February.
    _play(eng, owner, "create_invoice",
          {"customer": "Bright Dental", "items": [{"item": "Filling", "quantity": "5"}]},
          monkeypatch, "2026-02-10")
    # March invoice 270.00: 3 x Cleaning at 90.00.
    _, march = _play(eng, owner, "create_invoice",
                     {"customer": "Bright Dental",
                      "items": [{"item": "Cleaning", "quantity": "3"}]},
                     monkeypatch, "2026-03-05")
    march_number = march["data"]["number"]
    # March payment 200.00 against the March invoice.
    _, paid = _play(eng, owner, "record_payment",
                    {"customer": "Bright Dental", "amount": "200.00",
                     "invoice": march_number, "date": "2026-03-12"},
                    monkeypatch, "2026-03-12")
    pay_number = paid["data"]["number"]
    out = _read(eng, owner, "get_customer_statement",
                {"customer": "Bright Dental", "from": "2026-03-01", "to": "2026-03-31"},
                monkeypatch, "2026-11-15")
    text = out["text"]
    assert "Opening 500.00 USD" in text, text
    assert "05 Mar 2026" in text and march_number in text and "270.00" in text, text
    assert "12 Mar 2026" in text and pay_number in text and "200.00" in text, text
    assert "Invoiced 270.00" in text and "paid 200.00" in text, text
    assert "closing 570.00 USD" in text, text
    data = out["data"]
    assert data["customer"] == "Bright Dental"
    assert (data["opening"], data["invoiced"], data["paid"], data["closing"]) == (
        "500.00", "270.00", "200.00", "570.00")
    assert [(r["date"], r["number"], r["amount"]) for r in data["rows"]] == [
        ("2026-03-05", march_number, "270.00"), ("2026-03-12", pay_number, "-200.00")]
    assert [(a["what"], a["of"], a["value"]) for a in out["amounts"]] == [
        ("amount", "opening", "500.00"), ("row", march_number, "270.00"),
        ("row", pay_number, "-200.00"), ("amount", "invoiced", "270.00"),
        ("amount", "paid", "200.00"), ("total", "Bright Dental", "570.00")]


# --- 2. the refund adds and the write-off subtracts -------------------------------

def test_statement_refund_adds_and_writeoff_subtracts_in_rows_and_closing(books, monkeypatch):
    eng, owner = books
    # Opening 1000.00 in February.
    _play(eng, owner, "create_invoice",
          {"customer": "Bright Dental", "items": [{"item": "Filling", "quantity": "10"}]},
          monkeypatch, "2026-02-01")
    # A 300.00 invoice written off in full.
    _, written = _play(eng, owner, "create_invoice",
                       {"customer": "Bright Dental",
                        "items": [{"item": "Filling", "quantity": "3"}]},
                       monkeypatch, "2026-03-05")
    written_number = written["data"]["number"]
    _play(eng, owner, "write_off_invoice", {"invoice": written_number, "date": "2026-03-06"},
          monkeypatch, "2026-03-06")
    # A 200.00 invoice paid 300.00, then 90.00 refunded.
    _, billed = _play(eng, owner, "create_invoice",
                      {"customer": "Bright Dental",
                       "items": [{"item": "Filling", "quantity": "2"}]},
                      monkeypatch, "2026-03-10")
    billed_number = billed["data"]["number"]
    _, over = _play(eng, owner, "record_payment",
                    {"customer": "Bright Dental", "amount": "300.00",
                     "invoice": billed_number, "date": "2026-03-11"},
                    monkeypatch, "2026-03-11")
    over_number = over["data"]["number"]
    _, refunded = _play(eng, owner, "refund_customer",
                        {"customer": "Bright Dental", "amount": "90.00", "date": "2026-03-12"},
                        monkeypatch, "2026-03-12")
    refund_number = refunded["data"]["number"]
    out = _read(eng, owner, "get_customer_statement",
                {"customer": "Bright Dental", "from": "2026-03-01", "to": "2026-03-31"},
                monkeypatch, "2026-11-15")
    text = out["text"]
    # The refund adds, the write-off subtracts.
    assert refund_number in text and "90.00" in text, text
    assert "write-offs 300.00" in text or "300.00" in text, text
    # Closing: 1000 + 500 - 300 + 90 - 300 = 990.00.
    assert "closing 990.00 USD" in text, text
    data = out["data"]
    assert (data["opening"], data["invoiced"], data["paid"], data["closing"]) == (
        "1000.00", "500.00", "300.00", "990.00")
    assert data["refunds"] == "90.00"
    assert data["writeoffs"] == "300.00"
    by_number = {}
    for r in data["rows"]:
        by_number.setdefault(r["number"], []).append(r["amount"])
    assert by_number[refund_number] == ["90.00"], data["rows"]
    # The write-off row carries its invoice's number with a negative amount.
    assert "-300.00" in by_number[written_number], data["rows"]
    assert by_number[billed_number] == ["200.00"], data["rows"]
    assert by_number[over_number] == ["-300.00"], data["rows"]


# --- 3. from after to is refused ---------------------------------------------------

def test_statement_from_after_to_is_refused(books, monkeypatch):
    eng, owner = books
    refused = _refuse(eng, owner, "get_customer_statement",
                      {"customer": "Bright Dental", "from": "2026-03-31", "to": "2026-03-01"},
                      monkeypatch)
    assert refused["code"] == "date_range", refused


# --- 4. the document example -------------------------------------------------------

def test_document_example_in_text(books, monkeypatch):
    eng, owner = books
    _, invoice = _play(eng, owner, "create_invoice",
                       {"customer": "Bright Dental",
                        "items": [{"item": "Cleaning", "quantity": "3"}],
                        "discount_percent": 10},
                       monkeypatch)
    number = invoice["data"]["number"]
    out = _read(eng, owner, "get_invoice_document", {"invoice": number}, monkeypatch)
    text = out["text"]
    assert text.startswith("Invoice."), text
    assert "Subtotal 270.00" in text, text
    assert "Discount 27.00" in text, text
    assert "Total 243.00" in text, text
    assert "Paid 0.00" in text, text
    assert "Outstanding 243.00" in text, text
    assert NO_TAX_NOTICE not in text, text
    assert out["data"] == {"number": number, "total": "243.00", "outstanding": "243.00", "due_date": "2026-12-15",
                           "parties": [{"label": "Bill to", "name": "Bright Dental", "email": None,
                                        "city": None, "address": None}]}
    assert [(a["what"], a["value"]) for a in out["amounts"]] == [
        ("total", "243.00"), ("paid", "0.00"), ("outstanding", "243.00")]


# --- 5. draft, cancelled and credit note titles ------------------------------------

def test_document_titles_for_draft_cancelled_and_credit_note(books, monkeypatch):
    eng, owner = books
    _, draft = _play(eng, owner, "create_invoice",
                     {"customer": "Bright Dental",
                      "items": [{"item": "Cleaning", "quantity": "1"}],
                      "submit": False},
                     monkeypatch)
    draft_number = draft["data"]["number"]
    out = _read(eng, owner, "get_invoice_document", {"invoice": draft_number}, monkeypatch)
    assert out["text"].startswith("Draft Invoice."), out["text"]

    _, invoice = _play(eng, owner, "create_invoice",
                       {"customer": "Bright Dental",
                        "items": [{"item": "Cleaning", "quantity": "1"}]},
                       monkeypatch)
    cancel_number = invoice["data"]["number"]
    _play(eng, owner, "cancel_invoice", {"invoice": cancel_number}, monkeypatch)
    out = _read(eng, owner, "get_invoice_document", {"invoice": cancel_number}, monkeypatch)
    assert out["text"].startswith("Cancelled Invoice."), out["text"]

    _, billed = _play(eng, owner, "create_invoice",
                      {"customer": "Bright Dental",
                       "items": [{"item": "Cleaning", "quantity": "2"}]},
                      monkeypatch)
    _, credited = _play(eng, owner, "create_credit_note",
                        {"invoice": billed["data"]["number"], "everything": True},
                        monkeypatch)
    credit_number = credited["data"]["number"]
    out = _read(eng, owner, "get_invoice_document", {"invoice": credit_number}, monkeypatch)
    assert out["text"].startswith("Credit Note."), out["text"]
    assert "against" in out["text"] and billed["data"]["number"] in out["text"], out["text"]


# --- 6. deterministic bytes and unknown numbers ------------------------------------

def test_document_rendering_twice_is_identical_and_unknown_is_refused(books, monkeypatch):
    eng, owner = books
    _, invoice = _play(eng, owner, "create_invoice",
                       {"customer": "Bright Dental",
                        "items": [{"item": "Cleaning", "quantity": "3"}],
                        "discount_percent": 10},
                       monkeypatch)
    number = invoice["data"]["number"]
    first = _read(eng, owner, "get_invoice_document", {"invoice": number}, monkeypatch)
    second = _read(eng, owner, "get_invoice_document", {"invoice": number}, monkeypatch)
    assert first["text"] == second["text"]
    assert first["data"] == second["data"]

    html_first = _read(eng, owner, "get_invoice_document",
                       {"invoice": number, "format": "html"}, monkeypatch)
    html_second = _read(eng, owner, "get_invoice_document",
                        {"invoice": number, "format": "html"}, monkeypatch)
    assert html_first["text"] == html_second["text"]
    assert html_first["data"]["html"] == html_second["data"]["html"]
    assert "as HTML" in html_first["text"], html_first["text"]
    assert "<html>" in html_first["data"]["html"] and "</html>" in html_first["data"]["html"]
    assert "243.00" in html_first["data"]["html"]

    refused = _refuse(eng, owner, "get_invoice_document",
                      {"invoice": "INV-2099-99999"}, monkeypatch)
    assert refused["code"] == "invoice_unknown", refused

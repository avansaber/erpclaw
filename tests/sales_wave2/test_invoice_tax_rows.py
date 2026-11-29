"""The invoice document shows its tax, one row for each rate.

Sales stores the tax but get_invoice_document always printed the no-tax
notice with no tax row, while its total included the tax. The document
reads the stored tax through sales.invoice_tax and shows one row per rate,
so lines plus tax equal the total. No tax means no row and no notice.
"""
from __future__ import annotations

import re
from decimal import Decimal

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


def _read(eng, owner, action, fields, monkeypatch, day="2026-11-15"):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    out = door.act(eng, action, dict(fields), owner)
    assert out["kind"] == "read", out
    return out


@pytest.fixture
def books(monkeypatch):
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Harbor Dental Supply", "currency": "USD",
               "fiscal_year_start_month": 1, "date_order": "MDY",
               "time_zone": "UTC", "books_start": "2025-01-01"},
              monkeypatch, "2025-01-01")
        _play(eng, owner, "add_customer", {"name": "Bright Dental"}, monkeypatch, "2025-01-01")
        for name, price in (("Cleaning", "90.00"), ("Filling", "100.00")):
            _play(eng, owner, "add_item",
                  {"name": name, "price": price, "unit": "each", "kind": "service"},
                  monkeypatch, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _tax_amounts(text: str) -> list[Decimal]:
    """Each tax row's amount: 'Tax NAME on BASE = AMOUNT.' in document order."""
    return [Decimal(m.group(3).replace(",", ""))
            for m in re.finditer(r"Tax (.+?) on ([\d,]+\.\d+) = ([\d,]+\.\d+)\.", text)]


def _numbered(text: str, label: str) -> Decimal:
    m = re.search(rf"{label} ([\d,]+\.\d+)\.", text)
    assert m, f"{label} not in {text!r}"
    return Decimal(m.group(1).replace(",", ""))


def test_two_rates_show_two_rows_and_add_up(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"},
          monkeypatch, "2025-01-01")
    _play(eng, owner, "add_tax_rate", {"name": "CITY", "kind": "sale", "rate": "10"},
          monkeypatch, "2025-01-01")
    _, posted = _play(eng, owner, "create_invoice",
                      {"customer": "Bright Dental",
                       "items": [{"item": "Cleaning", "quantity": "1", "taxes": ["VAT"]},
                                 {"item": "Filling", "quantity": "1", "taxes": ["CITY"]}]},
                      monkeypatch)
    number = posted["data"]["number"]
    assert posted["data"]["total"] == "218.00"
    out = _read(eng, owner, "get_invoice_document", {"invoice": number}, monkeypatch)
    text = out["text"]
    assert "No tax calculated" not in text, text
    assert "VAT on 90.00 = 18.00" in text, text
    assert "CITY on 100.00 = 10.00" in text, text
    amounts = _tax_amounts(text)
    assert len(amounts) == 2, text
    assert _numbered(text, "Subtotal") + sum(amounts) == _numbered(text, "Total"), text
    html = _read(eng, owner, "get_invoice_document",
                 {"invoice": number, "format": "html"}, monkeypatch)["data"]["html"]
    assert "No tax calculated" not in html, html
    assert "VAT" in html and "18.00" in html, html
    assert "CITY" in html and "10.00" in html, html


def test_foreign_invoice_shows_tax_in_invoice_currency(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"},
          monkeypatch, "2025-01-01")
    _, posted = _play(eng, owner, "create_invoice",
                      {"customer": "Bright Dental",
                       "items": [{"item": "Cleaning", "quantity": "1", "rate": "100.00",
                                  "taxes": ["VAT"]}],
                       "currency": "EUR", "rate": "1.1"},
                      monkeypatch)
    number = posted["data"]["number"]
    out = _read(eng, owner, "get_invoice_document", {"invoice": number}, monkeypatch)
    text = out["text"]
    assert "No tax calculated" not in text, text
    # 20.00 EUR of tax, not the 22.00 USD the books post.
    assert "VAT on 100.00 = 20.00" in text, text
    assert "22.00" not in text, text
    amounts = _tax_amounts(text)
    assert len(amounts) == 1, text
    assert _numbered(text, "Subtotal") + sum(amounts) == _numbered(text, "Total"), text


def test_invoice_with_no_tax_shows_no_row_and_no_notice(books, monkeypatch):
    eng, owner = books
    _, posted = _play(eng, owner, "create_invoice",
                      {"customer": "Bright Dental",
                       "items": [{"item": "Cleaning", "quantity": "3"}]},
                      monkeypatch)
    number = posted["data"]["number"]
    out = _read(eng, owner, "get_invoice_document", {"invoice": number}, monkeypatch)
    text = out["text"]
    assert "No tax calculated" not in text, text
    assert "Tax " not in text, text
    assert _tax_amounts(text) == [], text
    assert _numbered(text, "Subtotal") == _numbered(text, "Total"), text
    html = _read(eng, owner, "get_invoice_document",
                 {"invoice": number, "format": "html"}, monkeypatch)["data"]["html"]
    assert "No tax calculated" not in html, html
    assert "Tax " not in html, html

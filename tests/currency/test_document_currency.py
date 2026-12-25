"""The invoice document is in the invoice's currency, and names it.

Every figure of the document, the tax rows included, is in the invoice
currency at that currency's scale; the text and the html name the currency
once ("Amounts in EUR."); a taxed foreign document adds up in its own money.
Made-up books only.
"""
from __future__ import annotations

import re
from decimal import Decimal

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

TODAY = "2026-11-15"
CUSTOMER = "Berlin Dental"


def _play(eng, owner, action, fields, monkeypatch, day=TODAY):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _document(eng, owner, monkeypatch, number, fmt="text"):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    out = door.act(eng, "get_invoice_document", {"invoice": number, "format": fmt}, owner)
    assert out["kind"] == "read", out
    return out


@pytest.fixture
def books(monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_TODAY", "2025-01-01")
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Document Money Co", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"},
              monkeypatch, "2025-01-01")
        _play(eng, owner, "add_customer", {"name": CUSTOMER}, monkeypatch, "2025-01-01")
        _play(eng, owner, "add_item",
              {"name": "Checkup", "price": "50.00", "unit": "each", "kind": "service"},
              monkeypatch, "2025-01-01")
        _play(eng, owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"},
              monkeypatch, "2025-01-01")
        _play(eng, owner, "add_tax_rate",
              {"name": "INC", "kind": "sale", "rate": "10", "price_included": True},
              monkeypatch, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _invoice(eng, owner, monkeypatch, items, currency=None, fx=None, **more):
    fields = {"customer": CUSTOMER, "items": items, **more}
    if currency is not None:
        fields["currency"] = currency
        fields["rate"] = fx
    return _play(eng, owner, "create_invoice", fields, monkeypatch)[1]["data"]["number"]


NUMBER = r"([\d,]+(?:\.\d+)?)"


def _figure(text: str, label: str) -> Decimal:
    m = re.search(rf"{label} {NUMBER}\.", text)
    assert m, f"{label} not in {text!r}"
    return Decimal(m.group(1).replace(",", ""))


def _added(text: str) -> list[Decimal]:
    return [Decimal(m.group(2).replace(",", ""))
            for m in re.finditer(rf"Tax \S+ on {NUMBER} = {NUMBER}\.", text)]


# --- the document names its currency -------------------------------------

def test_foreign_document_names_its_currency(books, monkeypatch):
    """On main the text and html of a 100.00 EUR invoice in USD books named no
    currency at all: "Total 100.00." read as books money."""
    eng, owner = books
    number = _invoice(eng, owner, monkeypatch,
                      [{"item": "Checkup", "quantity": "2", "rate": "50.00"}], "EUR", "1.1")
    out = _document(eng, owner, monkeypatch, number)
    text = out["text"]
    assert f"{number}, dated 15 Nov 2026, due 15 Dec 2026. Amounts in EUR. " in text, text
    assert "Total 100.00." in text and "USD" not in text, text
    assert [(a["what"], a["value"], a["currency"]) for a in out["amounts"]] == [
        ("total", "100.00", "EUR"), ("paid", "0.00", "EUR"), ("outstanding", "100.00", "EUR")]
    html = _document(eng, owner, monkeypatch, number, "html")
    assert html["text"] == f"Invoice {number} as HTML. Total 100.00 EUR, paid 0.00 EUR, outstanding 100.00 EUR."
    assert "<p>Amounts in EUR.</p>" in html["data"]["html"], html["data"]["html"]
    assert "USD" not in html["data"]["html"]


def test_home_document_names_the_books_currency(books, monkeypatch):
    eng, owner = books
    number = _invoice(eng, owner, monkeypatch, [{"item": "Checkup", "quantity": "2"}])
    out = _document(eng, owner, monkeypatch, number)
    assert "Amounts in USD. 2 x Checkup @ 50.00 = 100.00. Subtotal 100.00. Total 100.00." in out["text"], out["text"]
    assert out["data"] == {"number": number, "total": "100.00", "outstanding": "100.00", "due_date": "2026-12-15",
                           "parties": [{"label": "Bill to", "name": "Berlin Dental", "email": None,
                                        "city": None, "address": None}]}
    html = _document(eng, owner, monkeypatch, number, "html")["data"]["html"]
    assert "<p>Amounts in USD.</p>" in html, html


# --- every figure, the tax rows included, at the invoice's scale -------

@pytest.mark.parametrize("currency, fx, rate, figures", [
    ("KWD", "3.25", "50.125", {"line": "100.250", "subtotal": "100.250", "base": "100.250",
                               "tax": "20.050", "total": "120.300", "paid": "10.000",
                               "outstanding": "110.300"}),
    ("JPY", "0.0065", "5000", {"line": "10,000", "subtotal": "10,000", "base": "10,000",
                               "tax": "2,000", "total": "12,000", "paid": "10",
                               "outstanding": "11,990"}),
])
def test_tax_rows_and_figures_use_the_invoice_scale(books, monkeypatch, currency, fx, rate, figures):
    eng, owner = books
    number = _invoice(eng, owner, monkeypatch,
                      [{"item": "Checkup", "quantity": "2", "rate": rate, "taxes": ["VAT"]}],
                      currency, fx)
    _play(eng, owner, "record_payment", {"invoice": number, "amount": "10", "rate": fx}, monkeypatch)
    text = _document(eng, owner, monkeypatch, number)["text"]
    f = figures
    assert (f"= {f['line']}. Subtotal {f['subtotal']}. Tax VAT on {f['base']} = {f['tax']}. "
            f"Total {f['total']}. Paid {f['paid']}. Outstanding {f['outstanding']}.") in text, text


# --- a taxed foreign document adds up in its own money ---------------------

def test_taxed_foreign_document_adds_up(books, monkeypatch):
    """Lines, less the discount, plus the added tax equal the total; the
    included tax sits inside the lines. All in EUR, none in books money."""
    eng, owner = books
    number = _invoice(eng, owner, monkeypatch,
                      [{"item": "Checkup", "quantity": "2", "rate": "50.00", "taxes": ["VAT"]},
                       {"item": "Checkup", "quantity": "1", "rate": "110.00", "taxes": ["INC"]}],
                      "EUR", "1.1", discount_amount="10.00")
    text = _document(eng, owner, monkeypatch, number)["text"]
    assert "USD" not in text, text
    assert "Includes INC 10 % on " in text, text
    subtotal, discount, total = (_figure(text, "Subtotal"), _figure(text, "Discount"),
                                 _figure(text, "Total"))
    assert subtotal == Decimal("210.00"), text
    assert subtotal - discount + sum(_added(text)) == total, text

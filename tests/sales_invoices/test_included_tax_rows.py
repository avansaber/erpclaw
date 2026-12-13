"""The invoice document shows an included tax as included.

Every stored tax shows as "Tax {name} on {base} = {amount}.", even
when the tax is included in the price and the total keeps the price. An
included tax now reads "Includes {name} {rate} % on {base}: {amount}."
("Includes {name} on {base}: {amount}." for a fixed amount), inside the
Subtotal; Subtotal less Discount plus the added rows equals Total.
"""
from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import call_service
from erpclaw_sales import tables as t
from erpclaw_sales_documents.documents import render_invoice, render_invoice_html

COMPANY = "Harbor Dental Supply"
CUSTOMER = "Bright Dental"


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
              {"name": COMPANY, "currency": "USD",
               "fiscal_year_start_month": 1, "date_order": "MDY",
               "time_zone": "UTC", "books_start": "2025-01-01"},
              monkeypatch, "2025-01-01")
        _play(eng, owner, "add_customer", {"name": CUSTOMER}, monkeypatch, "2025-01-01")
        for name, price in (("Cleaning", "90.00"), ("Filling", "100.00"), ("Gadget", "120.00")):
            _play(eng, owner, "add_item",
                  {"name": name, "price": price, "unit": "each", "kind": "service"},
                  monkeypatch, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _numbered(text: str, label: str) -> Decimal:
    m = re.search(rf"{label} ([\d,]+\.\d+)\.", text)
    assert m, f"{label} not in {text!r}"
    return Decimal(m.group(1).replace(",", ""))


def _added_amounts(text: str) -> list[Decimal]:
    """Each added row's amount: 'Tax NAME on BASE = AMOUNT.' in document order."""
    return [Decimal(m.group(3).replace(",", ""))
            for m in re.finditer(r"Tax (.+?) on ([\d,]+\.\d+) = ([\d,]+\.\d+)\.", text)]


def _includes_rows(text: str) -> list[tuple[str, str | None, Decimal, Decimal]]:
    """Each included row: (name, rate or None, base, amount). Percent rows first."""
    out: list[tuple[str, str | None, Decimal, Decimal]] = []
    for m in re.finditer(r"Includes (.+?) (\S+) % on ([\d,]+\.\d+): ([\d,]+\.\d+)\.", text):
        out.append((m.group(1), m.group(2),
                    Decimal(m.group(3).replace(",", "")), Decimal(m.group(4).replace(",", ""))))
    # fixed rows have no percent; skip the ones already taken as percent rows
    for m in re.finditer(r"Includes (.+?) on ([\d,]+\.\d+): ([\d,]+\.\d+)\.", text):
        name = m.group(1)
        if "%" in name or name.strip().split()[-1] == "%":
            continue
        # a percent row's name part ends with "RATE %"; skip those
        if re.search(r"\S+ %$", name):
            continue
        out.append((name, None,
                    Decimal(m.group(2).replace(",", "")), Decimal(m.group(3).replace(",", ""))))
    return out


def _voucher_id(eng, voucher_type: str, number: str) -> str:
    table = t.invoice if voucher_type == "sales_invoice" else t.credit_note
    with eng.connect() as conn:
        return conn.execute(select(table.c.id).where(
            table.c.number == number)).scalar_one()


def _service_tax(eng, voucher_type: str, voucher_id: str) -> dict:
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        return call_service(ctx, "sales_documents", "sales.invoice_tax",
                            {"voucher_type": voucher_type, "voucher_id": voucher_id})


def test_included_only_reads_inside_the_subtotal(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "add_tax_rate",
          {"name": "VAT", "kind": "sale", "rate": "20", "price_included": True},
          monkeypatch, "2025-01-01")
    _, posted = _play(eng, owner, "create_invoice",
                      {"customer": CUSTOMER,
                       "items": [{"item": "Gadget", "quantity": "1", "taxes": ["VAT"]}]},
                      monkeypatch)
    number = posted["data"]["number"]
    assert posted["data"]["total"] == "120.00"
    out = _read(eng, owner, "get_invoice_document", {"invoice": number}, monkeypatch)
    text = out["text"]
    assert "Subtotal 120.00. Includes VAT 20 % on 100.00: 20.00. Total 120.00." in text, text
    assert "Tax VAT" not in text, text
    assert _added_amounts(text) == [], text
    assert _includes_rows(text) == [("VAT", "20", Decimal("100.00"), Decimal("20.00"))], text
    assert _numbered(text, "Subtotal") == _numbered(text, "Total") == Decimal("120.00"), text
    html = _read(eng, owner, "get_invoice_document",
                 {"invoice": number, "format": "html"}, monkeypatch)["data"]["html"]
    assert "<p>Includes VAT 20 % on 100.00: 20.00.</p>" in html, html
    assert "<p>Tax VAT" not in html, html
    assert html.count("<p>Includes ") == 1, html
    service = _service_tax(eng, "sales_invoice", _voucher_id(eng, "sales_invoice", number))
    assert service["taxes"] == [{"name": "VAT", "base": "100.00", "amount": "20.00",
                                 "included": True, "rate": "20"}], service
    assert (service["untaxed"], service["total"], service["currency"]) == (
        "100.00", "120.00", "USD"), service


def test_added_only_still_reads_as_tax(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"},
          monkeypatch, "2025-01-01")
    _play(eng, owner, "add_tax_rate", {"name": "CITY", "kind": "sale", "rate": "10"},
          monkeypatch, "2025-01-01")
    _, posted = _play(eng, owner, "create_invoice",
                      {"customer": CUSTOMER,
                       "items": [{"item": "Cleaning", "quantity": "1", "taxes": ["VAT"]},
                                 {"item": "Filling", "quantity": "1", "taxes": ["CITY"]}]},
                      monkeypatch)
    number = posted["data"]["number"]
    assert posted["data"]["total"] == "218.00"
    out = _read(eng, owner, "get_invoice_document", {"invoice": number}, monkeypatch)
    text = out["text"]
    assert "VAT on 90.00 = 18.00" in text, text
    assert "CITY on 100.00 = 10.00" in text, text
    assert "Includes " not in text, text
    assert _added_amounts(text) == [Decimal("10.00"), Decimal("18.00")], text
    assert _includes_rows(text) == [], text
    assert _numbered(text, "Subtotal") + sum(_added_amounts(text)) == _numbered(text, "Total"), text
    html = _read(eng, owner, "get_invoice_document",
                 {"invoice": number, "format": "html"}, monkeypatch)["data"]["html"]
    assert "<p>Tax CITY on 100.00 = 10.00.</p>" in html, html
    assert "<p>Tax VAT on 90.00 = 18.00.</p>" in html, html
    assert "Includes " not in html, html
    service = _service_tax(eng, "sales_invoice", _voucher_id(eng, "sales_invoice", number))
    assert service["taxes"] == [
        {"name": "CITY", "base": "100.00", "amount": "10.00", "included": False, "rate": "10"},
        {"name": "VAT", "base": "90.00", "amount": "18.00", "included": False, "rate": "20"}], service


def test_both_with_discount_adds_the_added_only(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "add_tax_rate",
          {"name": "VAT", "kind": "sale", "rate": "20", "price_included": True},
          monkeypatch, "2025-01-01")
    _play(eng, owner, "add_tax_rate", {"name": "CITY", "kind": "sale", "rate": "10"},
          monkeypatch, "2025-01-01")
    _, posted = _play(eng, owner, "create_invoice",
                      {"customer": CUSTOMER, "discount_percent": 10,
                       "items": [{"item": "Gadget", "quantity": "1", "taxes": ["VAT"]},
                                 {"item": "Filling", "quantity": "1", "taxes": ["CITY"]}]},
                      monkeypatch)
    number = posted["data"]["number"]
    assert posted["data"]["total"] == "207.00"
    out = _read(eng, owner, "get_invoice_document", {"invoice": number}, monkeypatch)
    text = out["text"]
    assert "Subtotal 220.00." in text, text
    assert "Discount 22.00." in text, text
    assert "Tax CITY on 90.00 = 9.00." in text, text
    assert "Includes VAT 20 % on 90.00: 18.00." in text, text
    assert text.index("Tax CITY") < text.index("Includes VAT"), text
    added = _added_amounts(text)
    assert added == [Decimal("9.00")], text
    assert _includes_rows(text) == [("VAT", "20", Decimal("90.00"), Decimal("18.00"))], text
    assert _numbered(text, "Subtotal") - _numbered(text, "Discount") + sum(added) == _numbered(
        text, "Total"), text
    html = _read(eng, owner, "get_invoice_document",
                 {"invoice": number, "format": "html"}, monkeypatch)["data"]["html"]
    assert "<p>Tax CITY on 90.00 = 9.00.</p>" in html, html
    assert "<p>Includes VAT 20 % on 90.00: 18.00.</p>" in html, html
    assert html.index("Tax CITY") < html.index("Includes VAT"), html
    service = _service_tax(eng, "sales_invoice", _voucher_id(eng, "sales_invoice", number))
    assert service["taxes"] == [
        {"name": "CITY", "base": "90.00", "amount": "9.00", "included": False, "rate": "10"},
        {"name": "VAT", "base": "90.00", "amount": "18.00", "included": True, "rate": "20"}], service


def test_credit_note_with_both_shows_positive_amounts(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "add_tax_rate",
          {"name": "VAT", "kind": "sale", "rate": "20", "price_included": True},
          monkeypatch, "2025-01-01")
    _play(eng, owner, "add_tax_rate", {"name": "CITY", "kind": "sale", "rate": "10"},
          monkeypatch, "2025-01-01")
    _, billed = _play(eng, owner, "create_invoice",
                      {"customer": CUSTOMER,
                       "items": [{"item": "Gadget", "quantity": "10", "taxes": ["VAT"]},
                                 {"item": "Filling", "quantity": "10", "taxes": ["CITY"]}]},
                      monkeypatch)
    _, credited = _play(eng, owner, "create_credit_note",
                        {"invoice": billed["data"]["number"],
                         "items": [{"item": "Gadget", "quantity": "1"},
                                   {"item": "Filling", "quantity": "1"}]},
                        monkeypatch)
    number = credited["data"]["number"]
    out = _read(eng, owner, "get_invoice_document", {"invoice": number}, monkeypatch)
    text = out["text"]
    assert text.startswith("Credit Note."), text
    assert "Tax CITY on 100.00 = 10.00." in text, text
    assert "Includes VAT 20 % on 100.00: 20.00." in text, text
    assert "-10.00" not in text and "-20.00" not in text, text
    assert "-100.00" not in text, text
    assert _added_amounts(text) == [Decimal("10.00")], text
    assert _includes_rows(text) == [("VAT", "20", Decimal("100.00"), Decimal("20.00"))], text
    for _, _, base, amount in _includes_rows(text):
        assert base > 0 and amount > 0, text
    for amount in _added_amounts(text):
        assert amount > 0, text
    html = _read(eng, owner, "get_invoice_document",
                 {"invoice": number, "format": "html"}, monkeypatch)["data"]["html"]
    assert "<p>Tax CITY on 100.00 = 10.00.</p>" in html, html
    assert "<p>Includes VAT 20 % on 100.00: 20.00.</p>" in html, html
    assert "-10.00" not in html and "-20.00" not in html, html
    service = _service_tax(eng, "sales_credit_note", _voucher_id(eng, "sales_credit_note", number))
    assert service["taxes"] == [
        {"name": "CITY", "base": "100.00", "amount": "10.00", "included": False, "rate": "10"},
        {"name": "VAT", "base": "100.00", "amount": "20.00", "included": True, "rate": "20"}], service


def test_fixed_included_shows_without_a_percent(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "add_tax_rate",
          {"name": "ECO", "kind": "sale", "fixed": "5.00", "price_included": True},
          monkeypatch, "2025-01-01")
    _, posted = _play(eng, owner, "create_invoice",
                      {"customer": CUSTOMER,
                       "items": [{"item": "Gadget", "quantity": "2", "taxes": ["ECO"]}]},
                      monkeypatch)
    number = posted["data"]["number"]
    assert posted["data"]["total"] == "240.00"
    out = _read(eng, owner, "get_invoice_document", {"invoice": number}, monkeypatch)
    text = out["text"]
    assert "Subtotal 240.00. Includes ECO on 230.00: 10.00. Total 240.00." in text, text
    assert "Includes ECO on 230.00: 10.00." in text, text
    assert "%" not in text.split("Includes ECO")[1].split(".")[0], text
    html = _read(eng, owner, "get_invoice_document",
                 {"invoice": number, "format": "html"}, monkeypatch)["data"]["html"]
    assert "<p>Includes ECO on 230.00: 10.00.</p>" in html, html
    service = _service_tax(eng, "sales_invoice", _voucher_id(eng, "sales_invoice", number))
    assert service["taxes"] == [{"name": "ECO", "base": "230.00", "amount": "10.00",
                                 "included": True, "rate": None}], service


def test_included_percent_keeps_its_places(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "add_tax_rate",
          {"name": "VAT", "kind": "sale", "rate": "6.25", "price_included": True},
          monkeypatch, "2025-01-01")
    _, posted = _play(eng, owner, "create_invoice",
                      {"customer": CUSTOMER,
                       "items": [{"item": "Filling", "quantity": "1", "rate": "106.25",
                                  "taxes": ["VAT"]}]},
                      monkeypatch)
    number = posted["data"]["number"]
    assert posted["data"]["total"] == "106.25"
    out = _read(eng, owner, "get_invoice_document", {"invoice": number}, monkeypatch)
    text = out["text"]
    assert "Includes VAT 6.25 % on 100.00: 6.25." in text, text
    html = _read(eng, owner, "get_invoice_document",
                 {"invoice": number, "format": "html"}, monkeypatch)["data"]["html"]
    assert "<p>Includes VAT 6.25 % on 100.00: 6.25.</p>" in html, html
    service = _service_tax(eng, "sales_invoice", _voucher_id(eng, "sales_invoice", number))
    assert service["taxes"] == [{"name": "VAT", "base": "100.00", "amount": "6.25",
                                 "included": True, "rate": "6.25"}], service


def test_stored_percent_drops_trailing_zeros():
    """The document shows the stored percent without trailing zeros, even when stored with them."""
    params: dict = {"title": "Invoice", "company_name": COMPANY, "customer_name": CUSTOMER,
                    "number": "INV-2026-00001", "posting_date": dt.date(2026, 11, 15),
                    "due_date": dt.date(2026, 12, 15), "original_invoice": None,
                    "lines": [{"quantity": Decimal("1"), "item": "Gadget",
                               "rate": Decimal("120.00"), "amount": Decimal("120.00")}],
                    "subtotal": Decimal("120.00"), "discount": None,
                    "taxes": [{"name": "VAT", "base": Decimal("100.00"),
                               "amount": Decimal("20.00"), "included": True, "rate": "20.00"}],
                    "tax_currency": "USD", "total": Decimal("120.00"), "paid": Decimal("0"),
                    "outstanding": Decimal("120.00"), "currency": "USD"}
    text = render_invoice(**params)
    assert "Includes VAT 20 % on 100.00: 20.00." in text, text
    assert "20.00 %" not in text, text
    html = render_invoice_html(**params)
    assert "<p>Includes VAT 20 % on 100.00: 20.00.</p>" in html, html
    params["taxes"] = [{"name": "VAT", "base": Decimal("100.00"), "amount": Decimal("6.50"),
                        "included": True, "rate": "6.50"}]
    assert "Includes VAT 6.5 % on 100.00: 6.50." in render_invoice(**params)
    assert "<p>Includes VAT 6.5 % on 100.00: 6.50.</p>" in render_invoice_html(**params)


def test_closing_line_names_the_books_own_company(books, monkeypatch):
    eng, owner = books
    _, posted = _play(eng, owner, "create_invoice",
                      {"customer": CUSTOMER,
                       "items": [{"item": "Cleaning", "quantity": "1"}]},
                      monkeypatch)
    number = posted["data"]["number"]
    out = _read(eng, owner, "get_invoice_document", {"invoice": number}, monkeypatch)
    text = out["text"]
    assert f"{COMPANY}." in text, text
    assert text.endswith(f"Thank you, {COMPANY}."), text
    assert text.count(COMPANY) == 2, text
    html = _read(eng, owner, "get_invoice_document",
                 {"invoice": number, "format": "html"}, monkeypatch)["data"]["html"]
    assert f"<p>{COMPANY}</p>" in html, html
    assert f"<p>Thank you, {COMPANY}.</p>" in html, html
    _, credited = _play(eng, owner, "create_credit_note",
                        {"invoice": number, "everything": True}, monkeypatch)
    credit = _read(eng, owner, "get_invoice_document",
                   {"invoice": credited["data"]["number"]}, monkeypatch)["text"]
    assert credit.endswith(f"Thank you, {COMPANY}."), credit
    credit_html = _read(eng, owner, "get_invoice_document",
                        {"invoice": credited["data"]["number"], "format": "html"},
                        monkeypatch)["data"]["html"]
    assert f"<p>Thank you, {COMPANY}.</p>" in credit_html, credit_html

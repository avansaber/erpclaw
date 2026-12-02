"""Each block alone and absent, in each form.

A named table past one page repeats its headings on each page.
"""
from __future__ import annotations

import datetime as dt

from erpclaw_core.documents import (
    Address,
    Branding,
    DocumentModel,
    Link,
    MoneyBlock,
    Party,
    PricedLine,
    Table,
    TableColumn,
    TaxRow,
    render_html,
    render_pdf,
    render_text,
)
from pdf_check import flat, page_count, text_of


def _branding() -> Branding:
    return Branding(company_name="Harbor Dental", profile={}, paper="A4")


def _base(**more) -> DocumentModel:
    fields = {
        "kind": "invoice",
        "template": "invoice-pdf/1",
        "title": "Invoice",
        "number": "INV-2026-00001",
        "date": dt.date(2026, 11, 15),
        "currency": "USD",
        "file_word": "Invoice",
        "references": ["INV-2026-00001, dated 15 Nov 2026, due 15 Dec 2026."],
        "currency_line": False,
        "closing": True,
    }
    fields.update(more)
    return DocumentModel(**fields)


def test_mark_present_and_absent():
    plain = _base()
    assert "Copy." not in render_text(plain, _branding())
    assert "<p>Copy</p>" not in render_html(plain, _branding())
    assert "Copy" not in flat(render_pdf(plain, _branding())[0])
    marked = _base(mark="Copy")
    assert "Invoice. Copy. Harbor Dental." in render_text(marked, _branding())
    assert "<p>Copy</p>" in render_html(marked, _branding())
    assert "Copy" in flat(render_pdf(marked, _branding())[0])


def test_parties_present_and_absent():
    assert "Bill to" not in render_text(_base(), _branding())
    model = _base(
        parties=[
            Party(label="Bill to", name="Bright Dental"),
            Party(
                label="Ship to",
                name="North Clinic",
                email="north@example.test",
                city="Springfield",
                address=Address(line1="44 Mill Lane", city="Springfield", postcode="01102", country="US"),
            ),
        ]
    )
    text = render_text(model, _branding())
    assert "Bill to: Bright Dental." in text
    assert "Ship to: North Clinic." in text
    assert "north@example.test" not in text
    html = render_html(model, _branding())
    assert "<p>Bill to: Bright Dental</p>" in html
    assert "<p>Ship to: North Clinic</p>" in html
    assert "north@example.test" not in html
    pdf_text = flat(render_pdf(model, _branding())[0])
    assert "Bill to: Bright Dental" in pdf_text
    assert "Ship to: North Clinic" in pdf_text
    assert "north@example.test" in pdf_text
    assert "44 Mill Lane" in pdf_text


def test_references_and_currency_line():
    model = _base(references=["First line.", "Second line."], currency_line=True)
    text = render_text(model, _branding())
    assert "First line. Second line. Amounts in USD." in text
    html = render_html(model, _branding())
    assert "<p>First line.</p><p>Second line.</p><p>Amounts in USD.</p>" in html
    pdf_text = flat(render_pdf(model, _branding())[0])
    assert "First line." in pdf_text and "Second line." in pdf_text


def test_terms_pdf_only():
    model = _base(terms="Payment terms: 30 days from the invoice date.")
    assert "Payment terms" not in render_text(model, _branding())
    assert "Payment terms" not in render_html(model, _branding())
    assert "Payment terms: 30 days from the invoice date." in flat(render_pdf(model, _branding())[0])


def test_lines_present_and_absent():
    assert " x " not in render_text(_base(), _branding())
    model = _base(lines=[PricedLine(item="Gadget", quantity="2", rate="50.00", amount="100.00")])
    assert "2 x Gadget @ 50.00 = 100.00." in render_text(model, _branding())
    html = render_html(model, _branding())
    assert "<th>Qty</th>" in html and "Gadget" in html
    assert "Gadget" in flat(render_pdf(model, _branding())[0])


def test_table_present_and_absent():
    assert "Serial" not in render_text(_base(), _branding())
    model = _base(
        table=Table(
            columns=[
                TableColumn(key="item", title="Item", width=5),
                TableColumn(key="serial", title="Serial", width=5, align="right"),
            ],
            rows=[{"item": "Pump", "serial": "SN-1"}, {"item": "Valve", "serial": "SN-2"}],
        )
    )
    assert "Item Pump; Serial SN-1. Item Valve; Serial SN-2." in render_text(model, _branding())
    html = render_html(model, _branding())
    assert "<th>Item</th>" in html and "SN-1" in html
    pdf_text = flat(render_pdf(model, _branding())[0])
    assert "Pump" in pdf_text and "SN-2" in pdf_text


def test_table_two_pages_repeats_headings():
    rows = [{"item": f"Coupling assembly with flanged housing, unit {num}", "serial": f"SN-{num:03d}"} for num in range(45)]
    model = _base(
        table=Table(
            columns=[TableColumn(key="item", title="ItemTitle", width=7), TableColumn(key="serial", title="SerialTitle", width=3)],
            rows=rows,
        )
    )
    raw = render_pdf(model, _branding())[0]
    assert page_count(raw) == 2
    assert text_of(raw).count("ItemTitle") >= 2
    assert text_of(raw).count("SerialTitle") >= 2


def test_money_present_and_absent():
    assert "Subtotal" not in render_text(_base(), _branding())
    model = _base(
        money=MoneyBlock(
            subtotal="220.00",
            discount="22.00",
            taxes=[
                TaxRow(name="CITY", base="90.00", amount="9.00", included=False, rate="10"),
                TaxRow(name="VAT", base="90.00", amount="18.00", included=True, rate="20.00"),
            ],
            tax_currency="USD",
            total="207.00",
            paid="100.00",
            due="107.00",
        )
    )
    text = render_text(model, _branding())
    for needle in (
        "Subtotal 220.00.",
        "Discount 22.00.",
        "Tax CITY on 90.00 = 9.00.",
        "Includes VAT 20 % on 90.00: 18.00.",
        "Total 207.00.",
        "Paid 100.00.",
        "Outstanding 107.00.",
    ):
        assert needle in text, needle
    html = render_html(model, _branding())
    for needle in ("<p>Subtotal 220.00.</p>", "<p>Discount 22.00.</p>", "<p>Total 207.00.</p>"):
        assert needle in html, needle
    pdf_text = flat(render_pdf(model, _branding())[0])
    for needle in ("Subtotal: 220.00 USD", "Discount: 22.00 USD", "Total: 207.00 USD", "Amount due: 107.00 USD"):
        assert needle in pdf_text, needle


def test_money_minimal():
    model = _base(money=MoneyBlock(subtotal="56.00", tax_currency="USD", total="56.00"))
    text = render_text(model, _branding())
    assert "Subtotal 56.00. Total 56.00." in text
    assert "Discount" not in text and "Paid" not in text


def test_link_present_and_absent():
    assert "https://" not in render_text(_base(), _branding())
    model = _base(link=Link(label="Pay now", url="https://pay.example.test/p/1"))
    assert "Pay now: https://pay.example.test/p/1." in render_text(model, _branding())
    html = render_html(model, _branding())
    assert '<a href="https://pay.example.test/p/1">https://pay.example.test/p/1</a>' in html
    assert "pay.example.test" in flat(render_pdf(model, _branding())[0])


def test_closing_present_and_absent():
    assert render_text(_base(), _branding()).endswith("Thank you, Harbor Dental.")
    assert render_text(_base(closing=False), _branding()).endswith("INV-2026-00001, dated 15 Nov 2026, due 15 Dec 2026.")

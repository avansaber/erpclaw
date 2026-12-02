"""The invoice and the estimate as a PDF, through the reads.

One document model feeds the text, the html and the PDF: the same input
makes the same bytes twice (pinned, so both builders make identical
files), and the PDF's text holds the lines, the tax rows and the total.
"""
from __future__ import annotations

import base64
import hashlib
import re
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core.common import company_ctx
from erpclaw_core.db import read_only

from pdf_text import flat, media_boxes, page_count, text_of


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _read(eng, owner, action, fields):
    out = door.act(eng, action, dict(fields), owner)
    assert out["kind"] == "read", out
    return out


def _pdf(eng, number: str) -> bytes:
    """The document's PDF bytes, as the mail and the route render them."""
    import erpclaw_sales_documents.documents as documents

    with read_only(eng) as conn:
        ctx = company_ctx(conn)
        out = documents.render_pdf_fn(ctx, documents.RenderPdfIn(number=number))
    assert out["media_type"] == "application/pdf"
    raw = base64.b64decode(out["pdf"])
    assert hashlib.sha256(raw).hexdigest() == out["sha256"]
    assert len(raw) == out["size"]
    return raw


def _invoice_pdf_name(number: str) -> str:
    return f"Invoice-{number}.pdf"


def test_same_invoice_twice_gives_the_same_pinned_bytes(engine):
    import erpclaw_sales_documents.documents as documents

    with read_only(engine) as conn:
        ctx = company_ctx(conn)
        first = documents.render_pdf_fn(ctx, documents.RenderPdfIn(number="INV-2025-00001"))
        second = documents.render_pdf_fn(ctx, documents.RenderPdfIn(number="INV-2025-00001"))
    assert first["pdf"] == second["pdf"]
    raw = base64.b64decode(first["pdf"])
    assert raw.startswith(b"%PDF-")
    assert first["name"] == _invoice_pdf_name("INV-2025-00001")
    assert first["template"] == "invoice-pdf/1"
    assert first["fpdf2"] == "2.9.0"
    # pinned: both builders make identical files for the same input
    assert first["sha256"] == "ef265a56c03ced80d5737e39b9b908788ea0ab8e97cffd6480497d1f1ea682d6"


def test_pdf_text_holds_lines_and_total(engine):
    raw = _pdf(engine, "INV-2025-00001")
    text = flat(raw)
    assert "Invoice" in text
    assert "INV-2025-00001" in text
    assert "Stark Manufacturing" in text
    assert "Acme Corporation" in text
    assert "Copper Wire" in text
    assert "Subtotal: 2,800.00 USD" in text
    assert "Total: 2,800.00 USD" in text
    assert "Paid: 2,800.00 USD" in text
    assert "Amount due: 0.00 USD" in text
    assert "Payment terms: 30 days from the invoice date." in text
    assert "Thank you, Stark Manufacturing." in text
    assert "Page 1 of 1" in text


def test_taxed_invoice_shows_one_row_per_rate_and_adds_up(engine):
    owner = door.person(engine)
    _play(engine, owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"})
    _play(engine, owner, "add_tax_rate", {"name": "CITY", "kind": "sale", "rate": "10"})
    _, posted = _play(engine, owner, "create_invoice",
                      {"customer": "Hooli",
                       "items": [{"item": "Copper Wire", "quantity": "1", "taxes": ["VAT"]},
                                 {"item": "Circuit Board", "quantity": "1", "taxes": ["CITY"]}]})
    number = posted["data"]["number"]
    text = flat(_pdf(engine, number))
    assert "Tax VAT on 28.00: 5.60 USD" in text
    assert "Tax CITY on 45.00: 4.50 USD" in text
    subtotal = Decimal(re.search(r"Subtotal: ([\d,]+\.\d+) USD", text).group(1).replace(",", ""))
    taxes = [Decimal(m.group(1).replace(",", ""))
             for m in re.finditer(r"Tax \w+ on [\d,]+\.\d+: ([\d,]+\.\d+) USD", text)]
    total = Decimal(re.search(r"Total: ([\d,]+\.\d+) USD", text).group(1).replace(",", ""))
    assert subtotal + sum(taxes) == total
    assert "Amount due: 83.10 USD" in text


def test_included_tax_says_included_and_is_not_added(engine):
    owner = door.person(engine)
    _play(engine, owner, "add_tax_rate",
          {"name": "VATIN", "kind": "sale", "rate": "20", "price_included": True})
    _, posted = _play(engine, owner, "create_invoice",
                      {"customer": "Hooli",
                       "items": [{"item": "Copper Wire", "quantity": "1", "taxes": ["VATIN"]}]})
    text = flat(_pdf(engine, posted["data"]["number"]))
    assert "Includes VATIN 20 % on 23.33: 4.67 USD" in text
    assert "Total: 28.00 USD" in text


def test_draft_cancelled_and_credit_note_titles(engine):
    owner = door.person(engine)
    _, draft = _play(engine, owner, "create_invoice",
                     {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}],
                      "submit": False})
    draft_text = flat(_pdf(engine, draft["data"]["number"]))
    assert draft_text.startswith("Draft Invoice")
    from erpclaw_sales import tables as t

    with engine.connect() as conn:
        cancelled = conn.execute(select(t.invoice.c.number).where(
            t.invoice.c.status == "cancelled")).scalars().first()
    assert cancelled is not None
    assert flat(_pdf(engine, cancelled)).startswith("Cancelled Invoice")
    _, posted = _play(engine, owner, "create_invoice",
                      {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]})
    _, credited = _play(engine, owner, "create_credit_note",
                        {"invoice": posted["data"]["number"], "everything": True})
    credit_text = flat(_pdf(engine, credited["data"]["number"]))
    assert credit_text.startswith("Credit Note")
    assert f"against {posted['data']['number']}" in credit_text


def test_twenty_lines_take_two_pages_with_repeated_headings(engine):
    owner = door.person(engine)
    filler = "Coupling assembly with flanged stainless housing rated for continuous duty, item"
    for i in range(3):
        _play(engine, owner, "add_item",
              {"name": f"{filler} {i}", "price": "10.00", "unit": "each", "kind": "service"})
    items = [{"item": f"{filler} {i % 3}", "quantity": "1"} for i in range(20)]
    _, posted = _play(engine, owner, "create_invoice", {"customer": "Hooli", "items": items})
    raw = _pdf(engine, posted["data"]["number"])
    assert page_count(raw) == 2
    assert "Page 1 of 2" in flat(raw) and "Page 2 of 2" in flat(raw)
    assert text_of(raw).count("Amount") >= 2  # the header row, on both pages


def test_unicode_customer_name_prints(engine):
    owner = door.person(engine)
    _play(engine, owner, "add_customer",
          {"name": "Zoë Ångström-Núñez", "email": "zoe@example.test"})
    _, posted = _play(engine, owner, "create_invoice",
                      {"customer": "Zoë Ångström-Núñez",
                       "items": [{"item": "Copper Wire", "quantity": "1"}]})
    assert "Zoë Ångström-Núñez" in flat(_pdf(engine, posted["data"]["number"]))


def test_long_item_name_renders(engine):
    owner = door.person(engine)
    name = "Coupling assembly with flanged stainless housing rated for continuous duty" * 2
    _play(engine, owner, "add_item",
          {"name": name[:200], "price": "10.00", "unit": "each", "kind": "service"})
    _, posted = _play(engine, owner, "create_invoice",
                      {"customer": "Hooli", "items": [{"item": name[:200], "quantity": "1"}]})
    text = flat(_pdf(engine, posted["data"]["number"]))
    assert "Coupling assembly" in text and "continuous duty" in text


def test_partly_paid_then_paid_shows_current_amounts(engine):
    owner = door.person(engine)
    _, posted = _play(engine, owner, "create_invoice",
                      {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]})
    number = posted["data"]["number"]
    assert "Amount due: 28.00 USD" in flat(_pdf(engine, number))
    _play(engine, owner, "record_payment", {"invoice": number, "amount": "10.00"})
    text = flat(_pdf(engine, number))
    assert "Paid: 10.00 USD" in text and "Amount due: 18.00 USD" in text
    _play(engine, owner, "record_payment", {"invoice": number, "amount": "18.00"})
    text = flat(_pdf(engine, number))
    assert "Paid: 28.00 USD" in text and "Amount due: 0.00 USD" in text


def test_estimate_pdf_shows_quote_and_valid_until(engine):
    owner = door.person(engine)
    _, created = _play(engine, owner, "create_estimate",
                       {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "2"}]})
    number = created["data"]["number"]
    text = flat(_pdf(engine, number))
    assert text.startswith("Quote")
    assert number in text and "Hooli" in text and "Copper Wire" in text
    assert "valid until" in text
    assert "Subtotal: 56.00 USD" in text and "Total: 56.00 USD" in text
    assert "Amount due" not in text and "Payment terms" not in text


def test_get_invoice_document_format_pdf_returns_text_and_link(engine):
    owner = door.person(engine)
    out = _read(engine, owner, "get_invoice_document",
                {"invoice": "INV-2025-00001", "format": "pdf"})
    assert "INV-2025-00001" in out["text"] and "Total 2,800.00" in out["text"]
    assert out["text"].endswith("PDF: http://127.0.0.1:8001/documents/INV-2025-00001.pdf.")
    assert out["data"]["pdf_url"] == "http://127.0.0.1:8001/documents/INV-2025-00001.pdf"
    assert out["data"]["number"] == "INV-2025-00001"
    assert "pdf" not in {k for k in out["data"] if k != "pdf_url"}


def test_get_estimate_document_text_html_and_pdf(engine):
    owner = door.person(engine)
    _, created = _play(engine, owner, "create_estimate",
                       {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "2"}]})
    number = created["data"]["number"]
    text_out = _read(engine, owner, "get_estimate_document", {"estimate": number})
    assert text_out["text"].startswith("Quote.")
    assert number in text_out["text"] and "Total 56.00." in text_out["text"]
    assert "valid until" in text_out["text"]
    assert text_out["data"] == {"number": number, "total": "56.00",
                               "valid_till": text_out["data"]["valid_till"],
                               "parties": [{"label": "Bill to", "name": "Hooli",
                                            "email": "payables@hooli.example",
                                            "city": "Mountain View", "address": None}]}
    html_out = _read(engine, owner, "get_estimate_document",
                     {"estimate": number, "format": "html"})
    assert "<h1>Quote</h1>" in html_out["data"]["html"]
    assert "as HTML" in html_out["text"] and "Total 56.00," in html_out["text"]
    pdf_out = _read(engine, owner, "get_estimate_document",
                    {"estimate": number, "format": "pdf"})
    assert pdf_out["text"].startswith("Quote.")
    assert pdf_out["data"]["pdf_url"] == f"http://127.0.0.1:8001/documents/{number}.pdf"


def test_unknown_numbers_refuse(engine):
    owner = door.person(engine)
    refused = door.act(engine, "get_invoice_document", {"invoice": "INV-2026-99999"}, owner)
    assert refused["kind"] == "refusal" and refused["code"] == "invoice_unknown", refused
    refused = door.act(engine, "get_estimate_document", {"estimate": "EST-2026-99999"}, owner)
    assert refused["kind"] == "refusal" and refused["code"] == "estimate_unknown", refused

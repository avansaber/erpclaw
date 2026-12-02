"""An invoice's payment terms line, from the invoice's own dates.

The days are the due date less the posting date, and the due date comes
from the customer's payment days. Thirty days read as before, byte for
byte; zero days are due on the invoice date; one day reads in the
singular; an opening invoice carries no terms line. The text, the html
and the PDF render one document model, so no form states other terms.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib

from erpclaw_core import door
from erpclaw_core.common import company_ctx
from erpclaw_core.db import read_only
from erpclaw_sales_documents import document_models
from erpclaw_sales_documents import documents
from erpclaw_sales_documents import pdf as pdf_render

from pdf_text import flat

DAY = "2026-11-15"
POSTING = dt.date(2026, 11, 15)

EXPECTED = {
    14: "Payment terms: 14 days from the invoice date.",
    0: "Payment due on the invoice date.",
    1: "Payment terms: 1 day from the invoice date.",
    30: "Payment terms: 30 days from the invoice date.",
}

# The seed invoice's PDF as pinned before the terms came from the dates.
SEED_PDF_SHA = "ef265a56c03ced80d5737e39b9b908788ea0ab8e97cffd6480497d1f1ea682d6"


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


def _stored(eng, number: str) -> dict:
    with read_only(eng) as conn:
        return documents.get_invoice_model(company_ctx(conn), number)


def _hub_model(eng, number: str) -> dict:
    """The invoice's model as the hub's invoice model service gives it."""
    with read_only(eng) as conn:
        return document_models.invoice_model_fn(company_ctx(conn),
                                                document_models.DocumentNumber(number=number))


def _pdf(eng, number: str) -> bytes:
    with read_only(eng) as conn:
        out = documents.render_pdf_fn(company_ctx(conn), documents.RenderPdfIn(number=number))
    return base64.b64decode(out["pdf"])


def _invoice_for(eng, owner, days: int | None) -> str:
    """A new invoice for a new customer with these payment days (None: not set)."""
    name = "Terms Customer" if days is None else f"Terms Customer {days}"
    fields = {"name": name} if days is None else {"name": name, "payment_days": days}
    _play(eng, owner, "add_customer", fields)
    _, posted = _play(eng, owner, "create_invoice",
                      {"customer": name, "items": [{"item": "Copper Wire", "quantity": "2"}]})
    return posted["data"]["number"]


def _says_terms(text: str) -> bool:
    return "Payment terms" in text or "Payment due" in text


def test_terms_line_counts_days_from_posting_to_due():
    for days, expected in EXPECTED.items():
        assert documents.terms_line(POSTING, POSTING + dt.timedelta(days=days)) == expected
    assert documents.terms_line(POSTING, POSTING + dt.timedelta(days=2)) == \
        "Payment terms: 2 days from the invoice date."


def test_terms_line_is_none_without_a_usable_due_date():
    assert documents.terms_line(POSTING, None) is None
    assert documents.terms_line(POSTING, POSTING - dt.timedelta(days=1)) is None


def test_opening_invoice_has_no_terms_line():
    assert documents.terms_line(POSTING, POSTING, opening=True) is None
    assert documents.terms_line(POSTING, POSTING + dt.timedelta(days=30), opening=True) is None
    assert documents.terms_line(POSTING, POSTING - dt.timedelta(days=9), opening=True) is None


def test_each_customer_days_give_their_own_terms_line(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    owner = door.person(engine)
    for days, expected in EXPECTED.items():
        number = _invoice_for(engine, owner, days)
        stored = _stored(engine, number)
        assert stored["opening"] is False
        assert stored["posting_date"] == POSTING
        assert stored["due_date"] == POSTING + dt.timedelta(days=days)
        assert _hub_model(engine, number)["terms"] == expected
        text = flat(_pdf(engine, number))
        assert expected in text, days
        assert text.count("Payment terms") + text.count("Payment due") == 1, days


def test_customer_without_days_reads_thirty_days(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    owner = door.person(engine)
    number = _invoice_for(engine, owner, None)
    stored = _stored(engine, number)
    assert stored["due_date"] == POSTING + dt.timedelta(days=30)
    assert EXPECTED[30] in flat(_pdf(engine, number))


def test_thirty_day_pdf_keeps_its_pinned_bytes(engine):
    stored = _stored(engine, "INV-2025-00001")
    assert (stored["due_date"] - stored["posting_date"]).days == 30
    raw = _pdf(engine, "INV-2025-00001")
    assert hashlib.sha256(raw).hexdigest() == SEED_PDF_SHA
    assert EXPECTED[30] in flat(raw)
    out, _ = pdf_render.render_invoice_pdf(stored)
    assert hashlib.sha256(out).hexdigest() == SEED_PDF_SHA


def test_opening_invoice_pdf_has_no_terms_line(engine):
    stored = _stored(engine, "INV-2025-00001")
    opening = dict(stored, opening=True, due_date=stored["posting_date"] - dt.timedelta(days=9))
    assert documents.to_document_model(opening).terms is None
    out, _ = pdf_render.render_invoice_pdf(opening)
    text = flat(out)
    assert not _says_terms(text)
    assert f"due {opening['due_date']:%d %b %Y}." in text


def test_credit_note_model_has_no_terms_line(engine):
    stored = _stored(engine, "INV-2025-00001")
    note = dict(stored, kind="credit_note", title="Credit Note", due_date=None,
                original_invoice="INV-2025-00001", number="CN-2025-00001")
    assert documents.to_document_model(note).terms is None


def test_three_renderings_agree(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    owner = door.person(engine)
    number = _invoice_for(engine, owner, 14)
    due = f"due {POSTING + dt.timedelta(days=14):%d %b %Y}."
    text = _read(engine, owner, "get_invoice_document", {"invoice": number})["text"]
    html = _read(engine, owner, "get_invoice_document",
                 {"invoice": number, "format": "html"})["data"]["html"]
    pdf = flat(_pdf(engine, number))
    for shown in (text, html, pdf):
        assert due in shown
        assert "30 days" not in shown
    # The terms line is the PDF's: the text and the html state no terms at all.
    assert not _says_terms(text) and not _says_terms(html)
    assert EXPECTED[14] in pdf


def test_three_renderings_agree_on_an_opening_invoice(engine):
    stored = _stored(engine, "INV-2025-00001")
    opening = dict(stored, opening=True, due_date=stored["posting_date"] - dt.timedelta(days=9))
    params = {key: opening[key] for key in documents._INVOICE_KEYS}
    for shown in (documents.render_invoice(**params), documents.render_invoice_html(**params),
                  flat(pdf_render.render_invoice_pdf(opening)[0])):
        assert not _says_terms(shown)

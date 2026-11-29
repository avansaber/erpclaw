"""Document reads check amounts in the document's currency."""
from erpclaw_core import door
from erpclaw_sales_documents import documents

from test_pdf_documents import _play, _read
from test_pdf_document_currency import _foreign_invoice


def test_jpy_invoice_text(engine):
    owner, number = _foreign_invoice(engine, "JPY")
    out = _read(engine, owner, "get_invoice_document", {"invoice": number, "format": "text"})
    assert "Total 101." in out["text"]
    assert "Outstanding 101." in out["text"]


def test_jpy_invoice_pdf(engine):
    owner, number = _foreign_invoice(engine, "JPY")
    out = _read(engine, owner, "get_invoice_document", {"invoice": number, "format": "pdf"})
    assert "Total 101." in out["text"]
    assert out["data"]["pdf_url"].endswith(f"/{number}.pdf")


def test_kwd_invoice_text(engine):
    owner, number = _foreign_invoice(engine, "KWD")
    out = _read(engine, owner, "get_invoice_document", {"invoice": number, "format": "text"})
    assert "Total 101.000." in out["text"]
    assert "Outstanding 101.000." in out["text"]


def test_usd_invoice_text(engine):
    owner = door.person(engine)
    out = _read(engine, owner, "get_invoice_document", {"invoice": "INV-2025-00001"})
    assert "Total 2,800.00." in out["text"]
    assert "Outstanding 0.00." in out["text"]


def test_jpy_estimate_text(engine, monkeypatch):
    owner = door.person(engine)
    _, posted = _play(engine, owner, "create_estimate", {
        "customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "2"}]})
    real_service = documents.call_service

    def foreign_quote(*args, **kwargs):
        return {**real_service(*args, **kwargs), "currency": "JPY"}

    monkeypatch.setattr(documents, "call_service", foreign_quote)
    out = _read(engine, owner, "get_estimate_document", {"estimate": posted["data"]["number"]})
    assert "Total 56." in out["text"]

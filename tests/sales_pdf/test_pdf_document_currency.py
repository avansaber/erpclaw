"""Document amounts use the currency stored on the document."""
from dataclasses import replace
from decimal import Decimal

from erpclaw_core import door
from erpclaw_core.common import company_ctx
from erpclaw_core.db import read_only
from erpclaw_sales_documents import documents

from pdf_text import flat
from test_pdf_documents import _pdf, _play


def _foreign_invoice(engine, currency="EUR"):
    owner = door.person(engine)
    _play(engine, owner, "set_exchange_rate", {"currency": currency, "rate": "1.1", "date": "2025-01-01"})
    _, posted = _play(engine, owner, "create_invoice", {
        "customer": "Hooli", "currency": currency,
        "items": [{"item": "Copper Wire", "quantity": "2", "rate": "28"},
                  {"item": "Circuit Board", "quantity": "1", "rate": "45"}]})
    return owner, posted["data"]["number"]


def _model(engine, number):
    with read_only(engine) as conn:
        return documents.get_invoice_model(company_ctx(conn), number)


def _render(model):
    params = {key: model[key] for key in documents._INVOICE_KEYS}
    return documents.render_invoice(**params), documents.render_invoice_html(**params)


def test_foreign_invoice(engine):
    owner, number = _foreign_invoice(engine)
    _play(engine, owner, "record_payment", {"invoice": number, "amount": "10.00"})
    model = _model(engine, number)
    assert model["currency"] == "EUR"
    assert [line["amount"] for line in model["lines"]] == [Decimal("56.00"), Decimal("45.00")]
    assert (model["subtotal"], model["total"], model["paid"], model["outstanding"]) == tuple(map(Decimal, ["101.00", "101.00", "10.00", "91.00"]))
    text, html = _render(model)
    for value in ("56.00", "45.00", "101.00", "10.00", "91.00"):
        assert value in text and value in html
    pdf = flat(_pdf(engine, number))
    for value in ("56.00", "45.00"):
        assert value in pdf
    for value in ("101.00", "10.00", "91.00"):
        assert f"{value} EUR" in pdf
    assert "USD" not in pdf


def test_foreign_credit_note(engine, monkeypatch):
    owner = door.person(engine)
    _, invoice = _play(engine, owner, "create_invoice", {"customer": "Hooli", "items": [
        {"item": "Copper Wire", "quantity": "2", "rate": "28"},
        {"item": "Circuit Board", "quantity": "1", "rate": "45"}]})
    _, posted = _play(engine, owner, "create_credit_note", {"invoice": invoice["data"]["number"], "everything": True})
    number = posted["data"]["number"]
    # Foreign credit creation is currently refused; emulate its stored row at the read boundary.
    class Connection:
        def __init__(self, conn):
            self.conn = conn
        def execute(self, query, *args, **kwargs):
            result = self.conn.execute(query, *args, **kwargs)
            if str(query).startswith("SELECT sales_credit_note."):
                rows = [dict(row, currency="EUR") for row in result.mappings().all()]
                class Rows:
                    def mappings(self):
                        return self
                    def all(self):
                        return rows
                    def __iter__(self):
                        return iter(rows)
                return Rows()
            return result
    with read_only(engine) as conn:
        ctx = company_ctx(conn)
        stored_taxes = documents._stored_taxes
        monkeypatch.setattr(documents, "_stored_taxes",
                            lambda _ctx, kind, ident: stored_taxes(ctx, kind, ident))
        model = documents.get_invoice_model(replace(ctx, conn=Connection(conn)), number)
    assert model["currency"] == "EUR"
    text, html = _render(model)
    for value in ("56.00", "45.00", "101.00", "0.00"):
        assert value in text and value in html
    pdf = flat(documents.pdf_render.render_invoice_pdf(model)[0])
    for value in ("101.00", "0.00"):
        assert f"{value} EUR" in pdf
    assert "56.00" in pdf and "45.00" in pdf
    assert "USD" not in pdf


def test_home_invoice_unchanged(engine):
    number = "INV-2025-00001"
    model = _model(engine, number)
    assert model["currency"] == "USD"
    assert "Total 2,800.00." in _render(model)[0]
    assert "Total: 2,800.00 USD" in flat(_pdf(engine, number))


def test_estimate_uses_service_currency(engine, monkeypatch):
    owner = door.person(engine)
    _, posted = _play(engine, owner, "create_estimate", {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "2"}]})
    real_service = documents.call_service
    def foreign_quote(*args, **kwargs):
        return {**real_service(*args, **kwargs), "currency": "EUR"}
    monkeypatch.setattr(documents, "call_service", foreign_quote)
    with read_only(engine) as conn:
        model = documents.get_estimate_model(company_ctx(conn), posted["data"]["number"])
    assert model["currency"] == "EUR"


def test_paid_uses_document_minor_units(engine):
    owner, number = _foreign_invoice(engine, "KWD")
    _play(engine, owner, "record_payment", {"invoice": number, "amount": "10.123"})
    model = _model(engine, number)
    assert model["paid"] == Decimal("10.123")
    assert model["outstanding"] == Decimal("90.877")

"""A new shipping address leaves the billing address and the invoice
document alone: the billing row is untouched, its card reads the same, and
the invoice PDF renders the same bytes from the same document text."""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.db import read_only

from erpclaw_sales.addresses import customer_address

from ship_books import owner, play, rows

BILLING = {"customer": "Hooli", "address_line1": "1 Market Street", "city": "Springfield",
           "postcode": "12345", "country": "US"}
SHIPPING = {"customer": "Hooli", "address_line1": "9 Warehouse Avenue", "city": "Shelbyville",
            "postcode": "54321", "country": "US"}


def _rows(eng, customer, kind):
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        party = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.name == customer,
            m.party.c.kind == "customer")).scalar_one()
        return [dict(r) for r in conn.execute(select(customer_address).where(
            customer_address.c.company_id == ctx.company_id,
            customer_address.c.customer_id == party,
            customer_address.c.kind == kind)).mappings()]


def _pdf(eng, number: str) -> tuple[str, str]:
    """The invoice PDF's sha256 and the document text it was rendered from."""
    import erpclaw_sales_documents.documents as documents

    with read_only(eng) as conn:
        out = documents.render_pdf_fn(company_ctx(conn), documents.RenderPdfIn(number=number))
    return out["sha256"], out["document"]


def _hooli_invoice(eng):
    from erpclaw_sales import tables as t

    with eng.connect() as conn:
        ctx = company_ctx(conn)
        party = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.name == "Hooli",
            m.party.c.kind == "customer")).scalar_one()
        return conn.execute(select(t.invoice.c.number).where(
            t.invoice.c.company_id == ctx.company_id, t.invoice.c.customer_id == party,
            t.invoice.c.status.in_(("submitted", "partly_paid", "paid"))).order_by(
            t.invoice.c.number).limit(1)).scalar_one()


def test_billing_row_and_card_read_the_same_after(engine):
    who = owner(engine)
    play(engine, who, "set_billing_address", BILLING)
    before = _rows(engine, "Hooli", "billing")
    assert len(before) == 1
    play(engine, who, "set_ship_to_address", SHIPPING)
    assert _rows(engine, "Hooli", "billing") == before
    assert len(_rows(engine, "Hooli", "shipping")) == 1
    card = door.act(engine, "set_billing_address", {"customer": "Hooli"}, who)
    assert card["kind"] == "card", card
    shown = rows(card)
    assert ("Address", "1 Market Street") in shown
    assert ("City", "Springfield") in shown
    assert ("Postcode", "12345") in shown
    assert ("Country", "US") in shown


def test_invoice_pdf_renders_the_same_after(engine):
    who = owner(engine)
    play(engine, who, "set_billing_address", BILLING)
    number = _hooli_invoice(engine)
    before_sha, before_text = _pdf(engine, number)
    assert "1 Market Street" in before_text
    play(engine, who, "set_ship_to_address", SHIPPING)
    after_sha, after_text = _pdf(engine, number)
    assert (after_sha, after_text) == (before_sha, before_text)
    assert "9 Warehouse Avenue" not in after_text

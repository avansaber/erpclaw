"""The hub matches today's sales document outputs byte for byte.

For each document made here, the hub's text, HTML and PDF of the matching
model equal today's renderers on the same inputs.
"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core.common import company_ctx
from erpclaw_core.db import read_only
from erpclaw_core.documents import (
    Branding,
    DocumentModel,
    render_html,
    render_pdf,
    render_text,
)
from erpclaw_sales_documents import documents
from erpclaw_sales_documents import pdf as pdf_render

FILE_WORDS = {"invoice": "Invoice", "credit_note": "Credit-Note", "estimate": "Quote"}


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _paper(profile: dict) -> str:
    return "Letter" if (profile.get("country") or "").strip().upper() == "US" else "A4"


def _to_hub(today: dict) -> tuple[DocumentModel, Branding]:
    kind = today["kind"]
    template = "estimate-pdf/1" if kind == "estimate" else "invoice-pdf/1"
    number = today["number"]
    posting = today["posting_date"]
    if kind == "estimate":
        refs = [f"{number}, dated {posting:%d %b %Y}, valid until {today['valid_till']:%d %b %Y}."]
    elif today.get("original_invoice") is not None:
        refs = [f"{number} against {today['original_invoice']}, dated {posting:%d %b %Y}."]
    elif today.get("due_date") is not None:
        refs = [f"{number}, dated {posting:%d %b %Y}, due {today['due_date']:%d %b %Y}."]
    else:
        refs = [f"{number}, dated {posting:%d %b %Y}."]
    billing = today.get("billing")
    address = None
    if billing is not None:
        from erpclaw_core.documents import Address

        address = Address(
            line1=billing.get("address_line1"),
            line2=billing.get("address_line2"),
            city=billing.get("city"),
            postcode=billing.get("postcode"),
            country=billing.get("country"),
        )
    from erpclaw_core.documents import MoneyBlock, Party, PricedLine, TaxRow

    customer = today["customer"]
    party = Party(
        label="Bill to",
        name=today["customer_name"],
        email=customer.get("email"),
        city=customer.get("city"),
        address=address,
    )
    lines = [
        PricedLine(
            item=item["item"],
            quantity=format(item["quantity"], "f"),
            unit=item.get("unit") or "unit",
            rate=format(item["rate"], "f"),
            amount=format(item["amount"], "f"),
        )
        for item in today["lines"]
    ]
    taxes = [
        TaxRow(
            name=item["name"],
            base=format(item["base"], "f"),
            amount=format(item["amount"], "f"),
            included=bool(item.get("included", False)),
            rate=item.get("rate"),
        )
        for item in today["taxes"]
    ]
    paid = today.get("paid")
    due = today.get("outstanding")
    money = MoneyBlock(
        subtotal=format(today["subtotal"], "f"),
        discount=None if today.get("discount") is None else format(today["discount"], "f"),
        taxes=taxes,
        tax_currency=today["tax_currency"],
        total=format(today["total"], "f"),
        paid=None if paid is None else format(paid, "f"),
        due=None if due is None else format(due, "f"),
    )
    model = DocumentModel(
        kind=kind,
        template=template,
        title=today["title"],
        number=number,
        date=posting,
        currency=today["currency"],
        file_word=FILE_WORDS[kind],
        parties=[party],
        references=refs,
        terms="Payment terms: 30 days from the invoice date." if kind == "invoice" else None,
        currency_line=kind in ("invoice", "credit_note"),
        lines=lines,
        money=money,
        closing=True,
    )
    branding = Branding(
        company_name=today["company_name"], profile=dict(today["profile"]), paper=_paper(today["profile"])
    )
    return model, branding


def _today_text_html(today: dict) -> tuple[str, str]:
    if today["kind"] == "estimate":
        params = {key: today[key] for key in documents._ESTIMATE_KEYS}
        return documents.render_estimate(**params), documents.render_estimate_html(**params)
    params = {key: today[key] for key in documents._INVOICE_KEYS}
    return documents.render_invoice(**params), documents.render_invoice_html(**params)


def _today_pdf(today: dict) -> tuple[bytes, dict]:
    if today["kind"] == "estimate":
        return pdf_render.render_estimate_pdf(today)
    return pdf_render.render_invoice_pdf(today)


def _check(today: dict) -> None:
    model, branding = _to_hub(today)
    want_text, want_html = _today_text_html(today)
    want_pdf, want_inputs = _today_pdf(today)
    assert render_text(model, branding) == want_text
    assert render_html(model, branding) == want_html
    got_pdf, got_inputs = render_pdf(model, branding)
    assert got_pdf == want_pdf
    assert got_inputs["template"] == want_inputs["template"]
    assert got_inputs["fpdf2"] == want_inputs["fpdf2"]
    assert got_inputs["font"] == want_inputs["font"]


def _model(engine, number: str) -> dict:
    with read_only(engine) as conn:
        return documents.get_document_model(company_ctx(conn), number)


def test_seed_invoice(engine):
    _check(_model(engine, "INV-2025-00001"))


def test_invoice_with_two_taxes_and_discount(engine):
    owner = door.person(engine)
    _play(engine, owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"})
    _play(engine, owner, "add_tax_rate", {"name": "CITY", "kind": "sale", "rate": "10"})
    _, posted = _play(
        engine,
        owner,
        "create_invoice",
        {
            "customer": "Hooli",
            "discount_percent": 10,
            "items": [
                {"item": "Copper Wire", "quantity": "1", "taxes": ["VAT"]},
                {"item": "Circuit Board", "quantity": "1", "taxes": ["CITY"]},
            ],
        },
    )
    _check(_model(engine, posted["data"]["number"]))


def test_included_percent_and_fixed(engine):
    owner = door.person(engine)
    _play(
        engine,
        owner,
        "add_tax_rate",
        {"name": "VATIN", "kind": "sale", "rate": "6.50", "price_included": True},
    )
    _play(
        engine,
        owner,
        "add_tax_rate",
        {"name": "ECO", "kind": "sale", "fixed": "5.00", "price_included": True},
    )
    _, first = _play(
        engine,
        owner,
        "create_invoice",
        {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "2", "taxes": ["VATIN"]}]},
    )
    _check(_model(engine, first["data"]["number"]))
    _, second = _play(
        engine,
        owner,
        "create_invoice",
        {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "2", "taxes": ["ECO"]}]},
    )
    _check(_model(engine, second["data"]["number"]))


def test_trailing_zeros_direct():
    today = {
        "kind": "invoice",
        "title": "Invoice",
        "company_name": "Harbor Dental Supply",
        "profile": {},
        "customer": {"name": "Bright Dental", "email": None, "city": None},
        "customer_name": "Bright Dental",
        "billing": None,
        "number": "INV-2026-00001",
        "posting_date": dt.date(2026, 11, 15),
        "due_date": dt.date(2026, 12, 15),
        "valid_till": None,
        "original_invoice": None,
        "lines": [
            {
                "quantity": Decimal("1"),
                "item": "Gadget",
                "rate": Decimal("120.00"),
                "amount": Decimal("120.00"),
            }
        ],
        "subtotal": Decimal("120.00"),
        "discount": None,
        "taxes": [
            {
                "name": "VAT",
                "base": Decimal("100.00"),
                "amount": Decimal("20.00"),
                "included": True,
                "rate": "20.00",
            }
        ],
        "tax_currency": "USD",
        "total": Decimal("120.00"),
        "paid": Decimal("0"),
        "given_back": None,
        "outstanding": Decimal("120.00"),
        "currency": "USD",
    }
    # Today's PDF needs a unit on each line; its text and HTML do not.
    # The hub takes a missing unit as "unit" in every form.
    for taxes in (
        today["taxes"],
        [
            {
                "name": "VAT",
                "base": Decimal("100.00"),
                "amount": Decimal("6.50"),
                "included": True,
                "rate": "6.50",
            }
        ],
    ):
        today["taxes"] = taxes
        model, branding = _to_hub(today)
        want_text, want_html = _today_text_html(today)
        assert render_text(model, branding) == want_text
        assert render_html(model, branding) == want_html
        assert model.lines is not None and model.lines[0].unit == "unit"
    today["lines"] = [
        {
            "quantity": Decimal("1"),
            "item": "Gadget",
            "unit": "each",
            "rate": Decimal("120.00"),
            "amount": Decimal("120.00"),
        }
    ]
    _check(today)


def test_draft_and_cancelled(engine):
    owner = door.person(engine)
    _, draft = _play(
        engine,
        owner,
        "create_invoice",
        {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}], "submit": False},
    )
    _check(_model(engine, draft["data"]["number"]))
    from erpclaw_sales import tables as sales_tables

    with engine.connect() as conn:
        cancelled = conn.execute(
            select(sales_tables.invoice.c.number).where(sales_tables.invoice.c.status == "cancelled")
        ).scalars().first()
    assert cancelled is not None
    _check(_model(engine, cancelled))


def test_credit_note(engine):
    owner = door.person(engine)
    _, posted = _play(
        engine, owner, "create_invoice", {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]}
    )
    _, credited = _play(engine, owner, "create_credit_note", {"invoice": posted["data"]["number"], "everything": True})
    _check(_model(engine, credited["data"]["number"]))


def test_quote(engine):
    owner = door.person(engine)
    _, created = _play(
        engine, owner, "create_estimate", {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "2"}]}
    )
    _check(_model(engine, created["data"]["number"]))


def test_foreign_currencies(engine):
    owner = door.person(engine)
    _play(engine, owner, "set_exchange_rate", {"currency": "EUR", "rate": "1.1", "date": "2025-01-01"})
    _, eur = _play(
        engine,
        owner,
        "create_invoice",
        {
            "customer": "Hooli",
            "currency": "EUR",
            "items": [
                {"item": "Copper Wire", "quantity": "2", "rate": "28"},
                {"item": "Circuit Board", "quantity": "1", "rate": "45"},
            ],
        },
    )
    _check(_model(engine, eur["data"]["number"]))
    _play(engine, owner, "set_exchange_rate", {"currency": "KWD", "rate": "3.25", "date": "2025-01-01"})
    _, kwd = _play(
        engine,
        owner,
        "create_invoice",
        {
            "customer": "Hooli",
            "currency": "KWD",
            "items": [{"item": "Copper Wire", "quantity": "2", "rate": "50.125"}],
        },
    )
    _check(_model(engine, kwd["data"]["number"]))


def test_profile_here_and_elsewhere(engine):
    owner = door.person(engine)
    _play(
        engine,
        owner,
        "set_company_profile",
        {
            "address_line1": "12 Main Street",
            "address_line2": "Suite 400",
            "city": "Springfield",
            "postcode": "01101",
            "country": "US",
            "email": "books@example.test",
            "phone": "+1-555-0100",
            "tax_number": "US-12345",
        },
    )
    _check(_model(engine, "INV-2025-00001"))
    _play(engine, owner, "set_company_profile", {"country": "DE", "city": "Berlin"})
    _check(_model(engine, "INV-2025-00001"))


def test_billing_address(engine):
    owner = door.person(engine)
    _play(
        engine,
        owner,
        "set_billing_address",
        {
            "customer": "Acme Corporation",
            "address_line1": "44 Mill Lane",
            "city": "Springfield",
            "postcode": "01102",
            "country": "US",
        },
    )
    _check(_model(engine, "INV-2025-00001"))


def test_unicode_name(engine):
    owner = door.person(engine)
    _play(engine, owner, "add_customer", {"name": "Zoë Ångström-Núñez", "email": "zoe@example.test"})
    _, posted = _play(
        engine,
        owner,
        "create_invoice",
        {"customer": "Zoë Ångström-Núñez", "items": [{"item": "Copper Wire", "quantity": "1"}]},
    )
    _check(_model(engine, posted["data"]["number"]))


def test_twenty_lines_two_pages(engine):
    from pdf_check import page_count

    owner = door.person(engine)
    filler = "Coupling assembly with flanged stainless housing rated for continuous duty, item"
    for num in range(3):
        _play(
            engine,
            owner,
            "add_item",
            {"name": f"{filler} {num}", "price": "10.00", "unit": "each", "kind": "service"},
        )
    items = [{"item": f"{filler} {num % 3}", "quantity": "1"} for num in range(20)]
    _, posted = _play(engine, owner, "create_invoice", {"customer": "Hooli", "items": items})
    today = _model(engine, posted["data"]["number"])
    _check(today)
    model, branding = _to_hub(today)
    _, _ = render_pdf(model, branding)
    want_pdf, _ = _today_pdf(today)
    assert page_count(want_pdf) == 2

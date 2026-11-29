"""The company profile and the billing address, each set by a card,
each shown on the PDF. Letter for US books, A4 elsewhere."""
from __future__ import annotations

import base64

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.db import read_only

from pdf_text import flat, media_boxes


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _pdf(eng, number: str) -> bytes:
    import erpclaw_sales_documents.documents as documents

    with read_only(eng) as conn:
        ctx = company_ctx(conn)
        out = documents.render_pdf_fn(ctx, documents.RenderPdfIn(number=number))
    return base64.b64decode(out["pdf"])


def _rows(card):
    return [(r["label"], r["value"]) for r in card["rows"]]


PROFILE = {"address_line1": "12 Main Street", "address_line2": "Suite 400", "city": "Springfield",
           "postcode": "01101", "country": "US", "email": "books@example.test",
           "phone": "+1-555-0100", "tax_number": "US-12345"}


def test_set_company_profile_cards_and_posts_nothing(engine):
    owner = door.person(engine)
    card, posted = _play(engine, owner, "set_company_profile", PROFILE)
    assert card["title"] == "Set the company profile"
    rows = _rows(card)
    assert ("Address", "12 Main Street; Suite 400") in rows
    assert ("City", "Springfield") in rows
    assert ("Postcode", "01101") in rows
    assert ("Country", "US") in rows
    assert ("Email", "books@example.test") in rows
    assert ("Phone", "+1-555-0100") in rows
    assert ("Tax number", "US-12345") in rows
    assert card["books"] == [{"text": "Nothing is posted.", "amount": None}]
    assert posted["data"] == {"name": "Stark Manufacturing"}
    assert posted["ledger"] == []
    with engine.connect() as conn:
        row = dict(conn.execute(select(m.company)).mappings().one())
    for key, value in PROFILE.items():
        assert row[key] == value


def test_profile_keeps_fields_left_out(engine):
    owner = door.person(engine)
    _play(engine, owner, "set_company_profile", PROFILE)
    card, _ = _play(engine, owner, "set_company_profile", {"city": "Shelbyville"})
    assert ("City", "Shelbyville") in _rows(card)
    assert ("Address", "12 Main Street; Suite 400") in _rows(card)
    with engine.connect() as conn:
        row = dict(conn.execute(select(m.company)).mappings().one())
    assert row["city"] == "Shelbyville" and row["address_line1"] == "12 Main Street"


def test_profile_refuses_a_bad_country_and_a_bad_email(engine):
    owner = door.person(engine)
    refused = door.act(engine, "set_company_profile", {"country": "United States"}, owner)
    assert refused["kind"] == "refusal" and refused["code"] == "country_bad", refused
    refused = door.act(engine, "set_company_profile", {"email": "not-an-email"}, owner)
    assert refused["kind"] == "refusal" and refused["code"] == "invalid_field", refused


def test_profile_shows_on_the_pdf(engine):
    owner = door.person(engine)
    _play(engine, owner, "set_company_profile", PROFILE)
    text = flat(_pdf(engine, "INV-2025-00001"))
    for needle in ("12 Main Street", "Suite 400", "Springfield", "01101", "books@example.test",
                   "+1-555-0100", "Tax number: US-12345"):
        assert needle in text, needle


def test_letter_for_us_books_a4_elsewhere(engine):
    owner = door.person(engine)
    assert media_boxes(_pdf(engine, "INV-2025-00001")) == ["/MediaBox [0 0 595.28 841.89]"]
    _play(engine, owner, "set_company_profile", {"country": "de"})
    assert media_boxes(_pdf(engine, "INV-2025-00001")) == ["/MediaBox [0 0 595.28 841.89]"]
    _play(engine, owner, "set_company_profile", {"country": "us"})
    assert media_boxes(_pdf(engine, "INV-2025-00001")) == ["/MediaBox [0 0 612 792]"]


def test_set_billing_address_cards_and_shows_on_the_pdf(engine):
    owner = door.person(engine)
    card, posted = _play(engine, owner, "set_billing_address",
                         {"customer": "Acme Corporation", "address_line1": "44 Mill Lane",
                          "city": "Springfield", "postcode": "01102", "country": "US"})
    assert card["title"] == "Set the billing address of Acme Corporation"
    rows = _rows(card)
    assert ("Customer", "Acme Corporation") in rows
    assert ("Address", "44 Mill Lane") in rows
    assert ("City", "Springfield") in rows
    assert ("Postcode", "01102") in rows
    assert ("Country", "US") in rows
    assert posted["data"] == {"customer": "Acme Corporation"}
    assert posted["ledger"] == []
    text = flat(_pdf(engine, "INV-2025-00001"))
    for needle in ("44 Mill Lane", "Springfield", "01102"):
        assert needle in text, needle


def test_billing_address_updates_and_keeps_fields_left_out(engine):
    owner = door.person(engine)
    _play(engine, owner, "set_billing_address",
          {"customer": "Hooli", "address_line1": "1 Infinite Loop", "city": "Cupertino"})
    card, _ = _play(engine, owner, "set_billing_address",
                    {"customer": "Hooli", "postcode": "95014"})
    assert ("Address", "1 Infinite Loop") in _rows(card)
    assert ("Postcode", "95014") in _rows(card)


def test_billing_address_refuses_without_a_first_line_or_a_customer(engine):
    owner = door.person(engine)
    refused = door.act(engine, "set_billing_address", {"customer": "Hooli", "city": "X"}, owner)
    assert refused["kind"] == "refusal" and refused["code"] == "address_line1_missing", refused
    refused = door.act(engine, "set_billing_address",
                       {"customer": "No Such Customer", "address_line1": "1 Main St"}, owner)
    assert refused["kind"] == "refusal" and refused["code"] == "customer_unknown", refused
    assert refused["next_action"] == "add_customer", refused

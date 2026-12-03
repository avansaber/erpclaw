"""Kept and changed shipping fields, and each refusal: a missing first
line, a bad country, a blank field, and an unknown customer."""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import company_ctx

from erpclaw_sales.addresses import customer_address, shipping_row

from ship_books import owner, play, refuse, rows

SHIPPING = {"customer": "Hooli", "address_line1": "9 Warehouse Avenue", "city": "Shelbyville",
            "postcode": "54321", "country": "US"}


def _row(eng, customer="Hooli"):
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        party = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.name == customer,
            m.party.c.kind == "customer")).scalar_one()
        return shipping_row(ctx, party)


def test_each_field_left_out_keeps_its_stored_value(engine):
    who = owner(engine)
    play(engine, who, "set_ship_to_address", SHIPPING)
    card, _ = play(engine, who, "set_ship_to_address", {"customer": "Hooli", "city": "Capital City"})
    shown = rows(card)
    assert ("Address", "9 Warehouse Avenue") in shown
    assert ("City", "Capital City") in shown
    assert ("Postcode", "54321") in shown
    assert ("Country", "US") in shown
    kept = _row(engine)
    assert (kept["address_line1"], kept["city"], kept["postcode"], kept["country"]) == (
        "9 Warehouse Avenue", "Capital City", "54321", "US")


def test_country_is_stored_uppercase(engine):
    card, _ = play(engine, owner(engine), "set_ship_to_address", {**SHIPPING, "country": "us"})
    assert ("Country", "US") in rows(card)
    assert _row(engine)["country"] == "US"


def test_first_line_missing_refuses(engine):
    refused = refuse(engine, owner(engine), "set_ship_to_address",
                     {"customer": "Initech", "city": "Capital City", "country": "US"})
    assert refused["code"] == "address_line1_missing", refused
    assert refused["field"] == "address_line1", refused


def test_bad_country_refuses(engine):
    refused = refuse(engine, owner(engine), "set_ship_to_address", {**SHIPPING, "country": "USA"})
    assert refused["code"] == "country_bad", refused
    assert refused["field"] == "country", refused


def test_blank_field_refuses(engine):
    refused = refuse(engine, owner(engine), "set_ship_to_address", {**SHIPPING, "city": " "})
    assert refused["code"] == "invalid_field", refused
    assert refused["field"] == "city", refused


def test_unknown_customer_refuses(engine):
    refused = refuse(engine, owner(engine), "set_ship_to_address",
                     {**SHIPPING, "customer": "Nobody Here"})
    assert refused["code"] == "customer_unknown", refused


def test_each_customer_keeps_its_own_shipping_row(engine):
    who = owner(engine)
    play(engine, who, "set_ship_to_address", SHIPPING)
    play(engine, who, "set_ship_to_address",
         {"customer": "Initech", "address_line1": "5 Factory Road", "city": "Capital City",
          "postcode": "10101", "country": "US"})
    assert _row(engine, "Hooli")["city"] == "Shelbyville"
    assert _row(engine, "Initech")["city"] == "Capital City"
    with engine.connect() as conn:
        n = conn.execute(select(customer_address.c.id).where(
            customer_address.c.kind == "shipping")).all()
    assert len(n) == 2

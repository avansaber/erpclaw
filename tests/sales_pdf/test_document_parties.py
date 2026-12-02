"""Parties in document reads, with and without a billing address."""
from __future__ import annotations

from erpclaw_core import door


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


def _party(name, email=None, city=None, address=None):
    return {"label": "Bill to", "name": name, "email": email, "city": city, "address": address}


def test_invoice_parties_without_billing(engine):
    owner = door.person(engine)
    _, posted = _play(engine, owner, "create_invoice",
                      {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]})
    number = posted["data"]["number"]
    expected = [_party("Hooli", "payables@hooli.example", "Mountain View", None)]
    for fmt in ("text", "html", "pdf"):
        out = _read(engine, owner, "get_invoice_document", {"invoice": number, "format": fmt})
        assert out["data"]["parties"] == expected, fmt


def test_invoice_parties_with_billing(engine):
    owner = door.person(engine)
    _play(engine, owner, "set_billing_address",
          {"customer": "Hooli", "address_line1": "1 Market Street", "city": "Springfield",
           "postcode": "12345", "country": "US"})
    _, posted = _play(engine, owner, "create_invoice",
                      {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]})
    number = posted["data"]["number"]
    address = {"line1": "1 Market Street", "line2": None, "city": "Springfield",
               "postcode": "12345", "country": "US"}
    expected = [_party("Hooli", "payables@hooli.example", "Mountain View", address)]
    for fmt in ("text", "html", "pdf"):
        out = _read(engine, owner, "get_invoice_document", {"invoice": number, "format": fmt})
        assert out["data"]["parties"] == expected, fmt


def test_credit_parties_with_and_without_billing(engine):
    owner = door.person(engine)
    _, posted = _play(engine, owner, "create_invoice",
                      {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]})
    _, cred = _play(engine, owner, "create_credit_note",
                    {"invoice": posted["data"]["number"], "everything": True})
    number = cred["data"]["number"]
    out = _read(engine, owner, "get_invoice_document", {"invoice": number})
    assert out["data"]["parties"] == [_party("Hooli", "payables@hooli.example", "Mountain View",
                                             None)]
    _play(engine, owner, "set_billing_address",
          {"customer": "Hooli", "address_line1": "9 Warehouse Avenue", "city": "Shelbyville",
           "postcode": "54321", "country": "US"})
    address = {"line1": "9 Warehouse Avenue", "line2": None, "city": "Shelbyville",
               "postcode": "54321", "country": "US"}
    out = _read(engine, owner, "get_invoice_document", {"invoice": number})
    assert out["data"]["parties"] == [_party("Hooli", "payables@hooli.example", "Mountain View",
                                             address)]


def test_quote_parties_with_and_without_billing(engine):
    owner = door.person(engine)
    _, created = _play(engine, owner, "create_estimate",
                       {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "2"}]})
    number = created["data"]["number"]
    out = _read(engine, owner, "get_estimate_document", {"estimate": number})
    assert out["data"]["parties"] == [_party("Hooli", "payables@hooli.example", "Mountain View",
                                             None)]
    _play(engine, owner, "set_billing_address",
          {"customer": "Hooli", "address_line1": "1 Market Street", "city": "Springfield",
           "postcode": "12345", "country": "US"})
    address = {"line1": "1 Market Street", "line2": None, "city": "Springfield",
               "postcode": "12345", "country": "US"}
    for fmt in ("text", "html", "pdf"):
        out = _read(engine, owner, "get_estimate_document", {"estimate": number, "format": fmt})
        assert out["data"]["parties"] == [_party("Hooli", "payables@hooli.example",
                                                 "Mountain View", address)], fmt

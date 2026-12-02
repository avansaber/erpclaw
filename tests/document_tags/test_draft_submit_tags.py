"""Draft invoices and bills with tags, submitted later: the legs come from the stored
sets, and a value frozen in between refuses the submit."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_purchases import tables as pt
from erpclaw_sales import tables as st

from helpers import approve, books_texts, entries, make_books, tagged_lines, values


@pytest.fixture
def books(monkeypatch):
    yield from make_books(monkeypatch)

CUSTOMER = "Northwind Traders"
SUPPLIER = "City Power"


def test_tagged_draft_invoice_submits_from_its_stored_sets(books):
    eng, owner = books
    _, draft = approve(eng, owner, "create_invoice", {
        "customer": CUSTOMER, "submit": False,
        "items": [{"item": "Copper Wire", "quantity": "3", "dimensions": {"Department": "North"}},
                  {"item": "Steel Rod", "quantity": "2", "dimensions": {"Department": "South"}}]})
    number = draft["data"]["number"]
    card = door.act(eng, "submit_invoice", {"invoice": number}, owner)
    assert card["kind"] == "card", card
    assert values(card, "Item") == [
        "3 x Copper Wire @ 20.00 = 60.00; tags Department: North",
        "2 x Steel Rod @ 10.00 = 20.00; tags Department: South"]
    assert books_texts(card)[:3] == [
        f"Accounts Receivable ({CUSTOMER}) +80.00",
        "Sales +60.00; tags Department: North",
        "Sales +20.00; tags Department: South"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    with eng.connect() as conn:
        inv_id = conn.execute(select(st.invoice.c.id).where(
            st.invoice.c.number == number)).scalar_one()
    legs = entries(eng, "sales_invoice", inv_id)
    assert [(leg["credit"], leg["tags"]) for leg in legs if leg["credit"] != "0.00"] == [
        ("60.00", {"Department": "North"}),
        ("20.00", {"Department": "South"})]


def test_value_frozen_between_draft_and_submit_refuses(books):
    eng, owner = books
    _, draft = approve(eng, owner, "create_invoice", {
        "customer": CUSTOMER, "submit": False,
        "items": [{"item": "Copper Wire", "quantity": "1", "dimensions": {"Department": "North"}}]})
    approve(eng, owner, "freeze_dimension_value", {"kind": "Department", "value": "North"})
    out = door.act(eng, "submit_invoice", {"invoice": draft["data"]["number"]}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "dimension_value_frozen"


def test_tagged_draft_bill_submits_from_its_stored_sets(books):
    eng, owner = books
    _, draft = approve(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "submit": False,
        "lines": [{"account": "Electricity", "amount": "250.00",
                   "dimensions": {"Department": "North", "Project": "Harbor"}}]})
    number = draft["data"]["number"]
    card = door.act(eng, "submit_bill", {"bill": number}, owner)
    assert card["kind"] == "card", card
    assert values(card, "Electricity") == ["250.00; tags Department: North, Project: Harbor"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    with eng.connect() as conn:
        bill_id = conn.execute(select(pt.purchase_bill.c.id).where(
            pt.purchase_bill.c.number == number)).scalar_one()
    legs = entries(eng, "supplier_bill", bill_id)
    debits = [leg for leg in legs if leg["debit"] != "0.00"]
    assert [(leg["account"], leg["debit"], leg["tags"]) for leg in debits] == [
        ("6200", "250.00", {"Department": "North", "Project": "Harbor"})]
    assert tagged_lines(eng, owner)["count"] == 1


def test_value_frozen_between_bill_draft_and_submit_refuses(books):
    eng, owner = books
    _, draft = approve(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "submit": False,
        "lines": [{"account": "Electricity", "amount": "250.00",
                   "dimensions": {"Department": "North"}}]})
    approve(eng, owner, "freeze_dimension_value", {"kind": "Department", "value": "North"})
    out = door.act(eng, "submit_bill", {"bill": draft["data"]["number"]}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "dimension_value_frozen"

"""Cancellations keep each line's tags, and a credit note copies the tags of the
invoice line it credits, so a credited tagged invoice nets to its true figure
by tag."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_purchases import tables as pt
from erpclaw_sales import tables as st

from helpers import approve, entries, make_books, tagged_lines


@pytest.fixture
def books(monkeypatch):
    yield from make_books(monkeypatch)

CUSTOMER = "Northwind Traders"
SUPPLIER = "City Power"


def test_cancel_of_a_tagged_invoice_keeps_the_tags(books):
    eng, owner = books
    _, posted = approve(eng, owner, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Copper Wire", "quantity": "1", "dimensions": {"Department": "North"}}]})
    number = posted["data"]["number"]
    _, cancelled = approve(eng, owner, "cancel_invoice", {"invoice": number})
    with eng.connect() as conn:
        inv_id = conn.execute(select(st.invoice.c.id).where(st.invoice.c.number == number)).scalar_one()
    mirror = entries(eng, "sales_invoice:reversal", inv_id)
    assert [(leg["account"], leg["debit"], leg["tags"]) for leg in mirror if leg["debit"] != "0.00"] == [
        ("4100", "20.00", {"Department": "North"})]
    assert all(leg["tags"] is None or leg["account"] == "4100" for leg in mirror)


def test_cancel_of_a_tagged_bill_keeps_the_tags(books):
    eng, owner = books
    _, posted = approve(eng, owner, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "250.00",
                   "dimensions": {"Department": "South"}}]})
    number = posted["data"]["number"]
    approve(eng, owner, "cancel_bill", {"bill": number})
    with eng.connect() as conn:
        bill_id = conn.execute(select(pt.purchase_bill.c.id).where(
            pt.purchase_bill.c.number == number)).scalar_one()
    mirror = entries(eng, "supplier_bill:reversal", bill_id)
    assert [(leg["account"], leg["credit"], leg["tags"]) for leg in mirror if leg["credit"] != "0.00"] == [
        ("6200", "250.00", {"Department": "South"})]


def test_frozen_value_refuses_the_cancel_of_a_tagged_invoice(books):
    eng, owner = books
    _, posted = approve(eng, owner, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Copper Wire", "quantity": "1", "dimensions": {"Department": "North"}}]})
    approve(eng, owner, "freeze_dimension_value", {"kind": "Department", "value": "North"})
    out = door.act(eng, "cancel_invoice", {"invoice": posted["data"]["number"]}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "dimension_value_frozen"


def test_credit_note_copies_the_credited_line_tags(books):
    eng, owner = books
    _, posted = approve(eng, owner, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Copper Wire", "quantity": "4", "dimensions": {"Department": "North"}},
                  {"item": "Steel Rod", "quantity": "2", "dimensions": {"Department": "South"}}]})
    number = posted["data"]["number"]
    _, credit = approve(eng, owner, "create_credit_note", {
        "invoice": number, "items": [{"item": "Copper Wire", "quantity": "1"}]})
    with eng.connect() as conn:
        note_id = conn.execute(select(st.credit_note.c.id).where(
            st.credit_note.c.number == credit["data"]["number"])).scalar_one()
    legs = entries(eng, "sales_credit_note", note_id)
    debits = [leg for leg in legs if leg["debit"] != "0.00"]
    assert len(debits) == 1
    assert debits[0]["tags"] == {"Department": "North"}
    assert debits[0]["debit"] == "20.00"
    by_tag = tagged_lines(eng, owner, group_by="kind")["groups"]
    north = next(group for group in by_tag if group["value"] == "North")
    assert (north["credit"], north["debit"]) == ("80.00", "20.00")
    south = next(group for group in by_tag if group["value"] == "South")
    assert (south["credit"], south["debit"]) == ("20.00", "0.00")

"""A credit note on a tagged invoice whose tax is included in the price debits each tag's sales at that tag's
untaxed figure, as the invoice credited it: the included tax comes out of each line, never out of the last tag
alone."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_sales import tables as st

from helpers import approve, entries, make_books


@pytest.fixture
def books(monkeypatch):
    yield from make_books(monkeypatch)


def test_everything_on_a_tagged_included_tax_invoice_credits_each_tag_its_untaxed(books):
    eng, owner = books
    approve(eng, owner, "add_tax_rate", {"name": "Included VAT", "kind": "sale", "rate": "20",
                                         "price_included": True})
    _, posted = approve(eng, owner, "create_invoice", {
        "customer": "Northwind Traders",
        "items": [{"item": "Copper Wire", "quantity": "4", "rate": "24.00", "taxes": ["Included VAT"],
                   "dimensions": {"Department": "North"}},
                  {"item": "Steel Rod", "quantity": "2", "rate": "12.00", "taxes": ["Included VAT"],
                   "dimensions": {"Department": "South"}}]})
    assert posted["data"]["total"] == "120.00", posted
    _, credit = approve(eng, owner, "create_credit_note", {"invoice": posted["data"]["number"],
                                                           "everything": True})
    assert credit["data"]["total"] == "120.00", credit
    with eng.connect() as conn:
        note_id = conn.execute(select(st.credit_note.c.id).where(
            st.credit_note.c.number == credit["data"]["number"])).scalar_one()
    legs = entries(eng, "sales_credit_note", note_id)
    assert [(leg["account"], leg["debit"], leg["tags"]) for leg in legs if leg["account"] == "4100"] == [
        ("4100", "80.00", {"Department": "North"}), ("4100", "20.00", {"Department": "South"})]
    assert [(leg["account"], leg["credit"]) for leg in legs if leg["account"] == "1200"] == [("1200", "120.00")]
    assert sum((Decimal(leg["debit"]) for leg in legs if leg["account"] not in ("1200", "4100")),
               Decimal(0)) == Decimal("20.00")

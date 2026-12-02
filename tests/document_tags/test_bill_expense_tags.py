"""Tagged bills and expenses, through the door on fresh made-up books: each bill
line's expense debit and the expense debit carry the tags; the payable, the
paid-from line and the tax lines never do."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_expenses import tables as et
from erpclaw_purchases import tables as t

from helpers import approve, books_texts, entries, make_books, rows, tagged_lines, values


@pytest.fixture
def books(monkeypatch):
    yield from make_books(monkeypatch)

SUPPLIER = "City Power"


def _bill_id(eng, number):
    with eng.connect() as conn:
        return conn.execute(select(t.purchase_bill.c.id).where(
            t.purchase_bill.c.number == number)).scalar_one()


def test_tagged_bill_posts_tagged_expense_debits(books):
    eng, owner = books
    card, posted = approve(eng, owner, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "250.00",
                   "dimensions": {"Department": "North"}},
                  {"account": "Rent", "amount": "100.00",
                   "dimensions": {"Department": "South"}}]})
    assert values(card, "Electricity") == ["250.00; tags Department: North"]
    assert values(card, "Rent") == ["100.00; tags Department: South"]
    assert card["books"][0]["text"].endswith("; tags Department: North")
    assert card["books"][1]["text"].endswith("; tags Department: South")
    assert not card["books"][2]["text"].endswith("North") and "tags" not in card["books"][2]["text"]
    legs = entries(eng, "supplier_bill", _bill_id(eng, posted["data"]["number"]))
    assert [(leg["account"], leg["debit"], leg["tags"]) for leg in legs if leg["debit"] != "0.00"] == [
        ("6200", "250.00", {"Department": "North"}),
        ("6100", "100.00", {"Department": "South"})]
    assert all(leg["tags"] is None for leg in legs if leg["credit"] != "0.00")
    assert tagged_lines(eng, owner)["count"] == 2


def test_tagged_bill_with_tax_and_in_foreign_currency(books):
    eng, owner = books
    approve(eng, owner, "add_tax_rate", {"name": "Input VAT", "kind": "purchase", "rate": "10"})
    _, posted = approve(eng, owner, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "100.00",
                   "taxes": ["Input VAT"], "dimensions": {"Department": "North"}}]})
    legs = entries(eng, "supplier_bill", _bill_id(eng, posted["data"]["number"]))
    debits = [leg for leg in legs if leg["debit"] != "0.00"]
    assert len(debits) == 2
    assert debits[0]["tags"] == {"Department": "North"}
    assert debits[1]["tags"] is None
    _, foreign = approve(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "currency": "EUR", "rate": "1.25",
        "lines": [{"account": "Electricity", "amount": "100.00",
                   "dimensions": {"Department": "South"}}]})
    legs = entries(eng, "supplier_bill", _bill_id(eng, foreign["data"]["number"]))
    debits = [leg for leg in legs if leg["debit"] != "0.00"]
    assert [leg["tags"] for leg in debits] == [{"Department": "South"}]
    assert all(leg["tags"] is None for leg in legs if leg["credit"] != "0.00")


def test_tagged_expense_posts_a_tagged_debit(books):
    eng, owner = books
    card, posted = approve(eng, owner, "record_expense", {
        "amount": "45.00", "account": "Electricity",
        "dimensions": {"Department": "North"}})
    assert rows(card)["Tags"]["value"] == "Department: North"
    assert books_texts(card) == [
        "Electricity +45.00; tags Department: North",
        "Bank -45.00"]
    with eng.connect() as conn:
        exp = dict(conn.execute(select(et.expense).where(
            et.expense.c.number == posted["data"]["number"])).mappings().one())
    assert exp["dimension_set_id"] is not None
    legs = entries(eng, "supplier_expense", exp["id"])
    assert [(leg["debit"], leg["tags"]) for leg in legs if leg["debit"] != "0.00"] == [
        ("45.00", {"Department": "North"})]
    assert [leg["tags"] for leg in legs if leg["credit"] != "0.00"] == [None]


def test_untagged_bill_and_expense_cards_are_plain(books):
    eng, owner = books
    card, _ = approve(eng, owner, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "250.00"}]})
    assert "tags" not in values(card, "Electricity")[0]
    assert all("tags" not in text for text in books_texts(card))
    card, _ = approve(eng, owner, "record_expense", {"amount": "45.00", "account": "Electricity"})
    assert "Tags" not in rows(card)
    assert all("tags" not in text for text in books_texts(card))

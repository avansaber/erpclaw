"""Tagged invoice lines, through the door on fresh made-up books: each tagged line's
sales leg carries its tags, grouped by tag set; the stored sets, the card rows
and the tagged-lines read show them."""
from __future__ import annotations

from decimal import Decimal

import pytest

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_sales import tables as t

from helpers import approve, books_texts, entries, make_books, stored_sets, tagged_lines, values

CUSTOMER = "Northwind Traders"


@pytest.fixture
def books(monkeypatch):
    yield from make_books(monkeypatch)


def _invoice(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(
            t.invoice.c.number == number)).mappings().one())


def test_two_tagged_lines_post_two_sales_legs(books):
    eng, owner = books
    card, posted = approve(eng, owner, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Copper Wire", "quantity": "3", "dimensions": {"Department": "North"}},
                  {"item": "Steel Rod", "quantity": "2", "dimensions": {"Department": "South"}}]})
    assert values(card, "Item") == [
        "3 x Copper Wire @ 20.00 = 60.00; tags Department: North",
        "2 x Steel Rod @ 10.00 = 20.00; tags Department: South"]
    assert books_texts(card) == [
        f"Accounts Receivable ({CUSTOMER}) +80.00",
        "Sales +60.00; tags Department: North",
        "Sales +20.00; tags Department: South"]
    assert len(stored_sets(eng, t.invoice_line, "invoice_id", _invoice(eng, posted["data"]["number"])["id"])) == 2
    legs = entries(eng, "sales_invoice", _invoice(eng, posted["data"]["number"])["id"])
    assert [(leg["account"], leg["credit"], leg["tags"]) for leg in legs if leg["credit"] != "0.00"] == [
        ("4100", "60.00", {"Department": "North"}),
        ("4100", "20.00", {"Department": "South"})]
    assert legs[0]["tags"] is None and legs[0]["party"] is not None
    shown = tagged_lines(eng, owner)
    assert shown["count"] == 2
    assert sorted(line["tags"] for line in shown["lines"]) == ["Department: North", "Department: South"]


def test_same_tags_make_one_leg_and_untagged_posts_two_lines(books):
    eng, owner = books
    _, posted = approve(eng, owner, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Copper Wire", "quantity": "1", "dimensions": {"Department": "North"}},
                  {"item": "Steel Rod", "quantity": "1", "dimensions": {"Department": "North"}}]})
    inv = _invoice(eng, posted["data"]["number"])
    legs = entries(eng, "sales_invoice", inv["id"])
    assert [(leg["account"], leg["credit"], leg["tags"]) for leg in legs if leg["credit"] != "0.00"] == [
        ("4100", "30.00", {"Department": "North"})]
    _, plain = approve(eng, owner, "create_invoice", {
        "customer": CUSTOMER, "items": [{"item": "Copper Wire", "quantity": "1"}]})
    legs = entries(eng, "sales_invoice", _invoice(eng, plain["data"]["number"])["id"])
    assert len(legs) == 2
    assert all(leg["tags"] is None for leg in legs)


def test_tagged_lines_with_a_creation_discount(books):
    eng, owner = books
    card, posted = approve(eng, owner, "create_invoice", {
        "customer": CUSTOMER, "discount_percent": "10",
        "items": [{"item": "Copper Wire", "quantity": "3", "dimensions": {"Department": "North"}},
                  {"item": "Steel Rod", "quantity": "2", "dimensions": {"Department": "South"}}]})
    assert posted["data"]["total"] == "72.00"
    legs = entries(eng, "sales_invoice", _invoice(eng, posted["data"]["number"])["id"])
    assert [(leg["credit"], leg["tags"]) for leg in legs if leg["credit"] != "0.00"] == [
        ("54.00", {"Department": "North"}),
        ("18.00", {"Department": "South"})]
    assert books_texts(card)[1:] == [
        "Sales +54.00; tags Department: North",
        "Sales +18.00; tags Department: South"]


def test_tagged_lines_with_an_added_tax(books):
    eng, owner = books
    approve(eng, owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "10"})
    card, posted = approve(eng, owner, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Copper Wire", "quantity": "3",
                   "taxes": ["VAT"], "dimensions": {"Department": "North"}},
                  {"item": "Steel Rod", "quantity": "2",
                   "taxes": ["VAT"], "dimensions": {"Department": "South"}}]})
    assert posted["data"]["total"] == "88.00"
    legs = entries(eng, "sales_invoice", _invoice(eng, posted["data"]["number"])["id"])
    by_account = {}
    for leg in legs:
        by_account.setdefault(leg["account"], []).append(leg)
    assert [(leg["credit"], leg["tags"]) for leg in by_account["4100"]] == [
        ("60.00", {"Department": "North"}),
        ("20.00", {"Department": "South"})]
    assert len(by_account["4100"]) == 2
    assert all(leg["tags"] is None for leg in legs if leg["account"] != "4100")
    assert books_texts(card)[1:3] == [
        "Sales +60.00; tags Department: North",
        "Sales +20.00; tags Department: South"]


def test_tagged_foreign_invoice_posts_one_leg_per_line(books):
    eng, owner = books
    card, posted = approve(eng, owner, "create_invoice", {
        "customer": CUSTOMER, "currency": "EUR", "rate": "1.25",
        "items": [{"item": "Copper Wire", "quantity": "3", "rate": "20.00",
                   "dimensions": {"Department": "North"}},
                  {"item": "Copper Wire", "quantity": "2", "rate": "20.00",
                   "dimensions": {"Department": "North"}}]})
    assert posted["data"]["currency"] == "EUR"
    legs = entries(eng, "sales_invoice", _invoice(eng, posted["data"]["number"])["id"])
    sales = [leg for leg in legs if leg["account"] == "4100"]
    assert len(sales) == 2
    assert all(leg["tags"] == {"Department": "North"} for leg in sales)
    assert all(leg["tags"] is None for leg in legs if leg["account"] != "4100")
    assert sum(1 for text in books_texts(card) if text.startswith("Sales +")) == 2


def test_changed_tags_give_another_card(books):
    eng, owner = books
    first = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Copper Wire", "quantity": "1", "dimensions": {"Department": "North"}}]}, owner)
    second = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Copper Wire", "quantity": "1", "dimensions": {"Department": "South"}}]}, owner)
    assert first["kind"] == "card" and second["kind"] == "card"
    assert first["digest"] != second["digest"]
    assert values(first, "Item") != values(second, "Item")


def test_home_legs_group_by_tag_set_with_last_leg_adjustment():
    from erpclaw_sales import service as s

    assert s.sale_legs(Decimal("80.00"), [Decimal("60.00"), Decimal("20.00")],
                       [{"Department": "North"}, {"Department": "South"}], [None, None], "sales") == [
        ("sales", Decimal("60.00"), {"Department": "North"}),
        ("sales", Decimal("20.00"), {"Department": "South"})]
    assert s.sale_legs(Decimal("30.00"), [Decimal("20.00"), Decimal("10.00")],
                       [{"Department": "North"}, {"Department": "North"}], [None, None], "sales") == [
        ("sales", Decimal("30.00"), {"Department": "North"})]
    assert s.sale_legs(Decimal("80.00"), [Decimal("60.00"), Decimal("20.00")],
                       [None, None], [None, None], "sales") == [("sales", Decimal("80.00"), None)]
    legs = s.sale_legs(Decimal("100.00"), [Decimal("60.00"), Decimal("39.99")],
                       [{"Department": "North"}, {"Department": "South"}], [None, None], "sales")
    assert [amount for _, amount, _ in legs] == [Decimal("60.00"), Decimal("40.00")]

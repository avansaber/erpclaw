"""The list of tagged lines names a bill by its number, and a tag with costs and income shows both sides."""
from __future__ import annotations

import pytest

from helpers import approve, make_books, tagged_lines
from erpclaw_core import door


@pytest.fixture
def books(monkeypatch):
    yield from make_books(monkeypatch)


def test_a_tagged_bill_shows_its_number_not_an_internal_id(books):
    eng, owner = books
    _, posted = approve(eng, owner, "record_bill", {
        "supplier": "City Power",
        "lines": [{"account": "Electricity", "amount": "250.00", "dimensions": {"Department": "North"}}]})
    number = posted["data"]["number"]
    data = tagged_lines(eng, owner)
    assert {line["voucher"] for line in data["lines"]} == {number}
    out = door.act(eng, "list_tagged_lines", {}, owner)
    assert number in out["text"]
    assert len(out["text"].split("\n")) >= 2
    assert all(len(line["voucher"]) < 30 for line in data["lines"])


def test_a_tag_with_costs_and_income_shows_both_and_the_difference(books):
    eng, owner = books
    approve(eng, owner, "record_bill", {
        "supplier": "City Power",
        "lines": [{"account": "Electricity", "amount": "250.00", "dimensions": {"Department": "North"}}]})
    approve(eng, owner, "create_invoice", {
        "customer": "Northwind Traders",
        "items": [{"item": "Copper Wire", "quantity": "5", "dimensions": {"Department": "North"}}]})
    out = door.act(eng, "list_tagged_lines", {"group_by": "kind"}, owner)
    assert out["kind"] == "read", out
    assert "  North: costs 250.00, income 100.00, difference 150.00" in out["text"].split("\n")
    assert {"what": "row", "of": "North costs", "value": "250.00", "currency": "USD"} in out["amounts"]
    assert {"what": "row", "of": "North income", "value": "100.00", "currency": "USD"} in out["amounts"]
    assert {"what": "row", "of": "North", "value": "150.00", "currency": "USD"} in out["amounts"]


def test_a_question_about_one_tag_shows_both_sides_and_the_difference(books):
    eng, owner = books
    approve(eng, owner, "record_bill", {
        "supplier": "City Power",
        "lines": [{"account": "Electricity", "amount": "100.00", "dimensions": {"Department": "North"}}]})
    approve(eng, owner, "create_invoice", {
        "customer": "Northwind Traders",
        "items": [{"item": "Copper Wire", "quantity": "5", "dimensions": {"Department": "North"}}]})
    out = door.act(eng, "list_tagged_lines", {"kind": "Department", "value": "North"}, owner)
    assert out["kind"] == "read", out
    assert "  North: costs 100.00, income 100.00, difference 0.00" in out["text"].split("\n")
    assert out["data"]["costs"] == "100.00" and out["data"]["income"] == "100.00" and out["data"]["net"] == "0.00"
    for what, value in (("North costs", "100.00"), ("North income", "100.00"), ("North", "0.00")):
        assert {"what": "row", "of": what, "value": value, "currency": "USD"} in out["amounts"]


def test_a_question_about_a_tag_with_costs_only_has_no_second_side(books):
    eng, owner = books
    approve(eng, owner, "record_bill", {
        "supplier": "City Power",
        "lines": [{"account": "Electricity", "amount": "100.00", "dimensions": {"Department": "North"}}]})
    out = door.act(eng, "list_tagged_lines", {"kind": "Department", "value": "North"}, owner)
    assert "costs" not in out["text"] and "costs" not in out["data"]


def test_a_tag_with_more_income_than_costs_shows_a_negative_difference(books):
    eng, owner = books
    approve(eng, owner, "record_bill", {
        "supplier": "City Power",
        "lines": [{"account": "Electricity", "amount": "40.00", "dimensions": {"Department": "North"}}]})
    approve(eng, owner, "create_invoice", {
        "customer": "Northwind Traders",
        "items": [{"item": "Copper Wire", "quantity": "5", "dimensions": {"Department": "North"}}]})
    out = door.act(eng, "list_tagged_lines", {"group_by": "kind"}, owner)
    assert out["kind"] == "read", out
    assert "  North: costs 40.00, income 100.00, difference -60.00" in out["text"].split("\n")
    assert {"what": "row", "of": "North", "value": "-60.00", "currency": "USD"} in out["amounts"]


def test_a_tagged_invoice_shows_its_number_not_an_internal_id(books):
    eng, owner = books
    _, sold = approve(eng, owner, "create_invoice", {
        "customer": "Northwind Traders",
        "items": [{"item": "Copper Wire", "quantity": "5", "dimensions": {"Department": "North"}}]})
    number = sold["data"]["number"]
    data = tagged_lines(eng, owner)
    assert {line["voucher"] for line in data["lines"]} == {number}
    assert number in door.act(eng, "list_tagged_lines", {}, owner)["text"]

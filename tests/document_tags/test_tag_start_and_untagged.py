"""The list by tag counts the money set aside before the start of the books; a name that is a tag says so; a card
without the tags the books use says so in a row, and warns when the last document of the party had a tag."""
from __future__ import annotations

import pytest

from helpers import approve, make_books, values
from erpclaw_books_server import text
from erpclaw_core import door


@pytest.fixture
def books(monkeypatch):
    yield from make_books(monkeypatch)


@pytest.fixture
def empty_tag_books(monkeypatch):
    """The same books before their first tag kind."""
    yield from make_books(monkeypatch, kinds=False)


def _harbor_books(eng, owner, *, year_end: bool = False):
    """Money set aside for Harbor at the start, a cost and an income with the tag; with `year_end`, an equity line
    with the tag after the start as well."""
    approve(eng, owner, "record_journal", {"date": "2025-01-01", "lines": [
        {"account": "1100", "debit": "1000.00"},
        {"account": "3900", "credit": "1000.00", "dimensions": {"Project": "Harbor"}}]})
    approve(eng, owner, "record_bill", {"supplier": "City Power", "lines": [
        {"account": "Electricity", "amount": "250.00", "dimensions": {"Project": "Harbor"}}]})
    approve(eng, owner, "create_invoice", {"customer": "Northwind Traders", "items": [
        {"item": "Copper Wire", "quantity": "5", "dimensions": {"Project": "Harbor"}}]})
    if year_end:
        approve(eng, owner, "record_journal", {"date": "2025-12-31", "lines": [
            {"account": "3100", "debit": "300.00", "dimensions": {"Project": "Harbor"}},
            {"account": "3900", "credit": "300.00"}]})


def _harbor(eng, owner, **more):
    out = door.act(eng, "list_tagged_lines", {"kind": "Project", "value": "Harbor", **more}, owner)
    assert out["kind"] == "read", out
    return out


def test_a_tag_with_a_line_before_the_start_shows_what_is_left(books):
    eng, owner = books
    _harbor_books(eng, owner)
    out = _harbor(eng, owner)
    lines = out["text"].split("\n")
    assert "  Harbor: costs 250.00, income 100.00, set aside before the start 1,000.00, left 850.00" in lines
    assert not any("other accounts" in line for line in lines)
    assert out["data"]["set_aside"] == "1000.00" and out["data"]["left"] == "850.00"
    assert out["data"]["costs"] == "250.00" and out["data"]["income"] == "100.00" and out["data"]["net"] == "150.00"
    rows = [(a["of"], a["value"]) for a in out["amounts"]]
    assert rows == [("Harbor costs", "250.00"), ("Harbor income", "100.00"), ("Harbor set aside", "1000.00"),
                    ("Harbor left", "850.00"), (None, "150.00")]


def test_a_start_line_alone_shows_the_tag_line_with_no_costs_and_no_income(books):
    eng, owner = books
    approve(eng, owner, "record_journal", {"date": "2025-01-01", "lines": [
        {"account": "1100", "debit": "1000.00"},
        {"account": "3900", "credit": "1000.00", "dimensions": {"Project": "Harbor"}}]})
    out = _harbor(eng, owner, **{"from": "2025-01-01"})
    assert "  Harbor: costs 0.00, income 0.00, set aside before the start 1,000.00, left 1,000.00" in \
        out["text"].split("\n")


def test_a_debit_on_an_equity_line_at_the_start_is_set_aside_below_zero(books):
    eng, owner = books
    approve(eng, owner, "record_journal", {"date": "2025-01-01", "lines": [
        {"account": "3900", "debit": "200.00", "dimensions": {"Project": "Harbor"}},
        {"account": "1100", "credit": "200.00"}]})
    out = _harbor(eng, owner)
    assert "  Harbor: costs 0.00, income 0.00, set aside before the start -200.00, left -200.00" in \
        out["text"].split("\n")
    assert out["data"]["set_aside"] == out["data"]["left"] == "-200.00"
    rows = [(a["of"], a["value"]) for a in out["amounts"]]
    assert ("Harbor set aside", "-200.00") in rows and ("Harbor left", "-200.00") in rows


def test_an_equity_line_after_the_start_stays_on_the_line_of_other_accounts(books):
    eng, owner = books
    _harbor_books(eng, owner, year_end=True)
    lines = _harbor(eng, owner)["text"].split("\n")
    assert "  Harbor: costs 250.00, income 100.00, set aside before the start 1,000.00, left 850.00" in lines
    assert "  Lines on other accounts: 300.00, not in the total" in lines
    later = _harbor(eng, owner, **{"from": "2025-02-01"})
    assert "set aside" not in later["text"] and "set_aside" not in later["data"]
    assert "  Harbor: costs 250.00, income 100.00, difference 150.00" in later["text"].split("\n")


def test_a_customer_name_that_is_a_tag_says_so(books):
    eng, owner = books
    out = door.act(eng, "record_payment", {"customer": "Harbor", "amount": "10.00"}, owner)
    assert out["kind"] == "refusal" and out["code"] == "customer_unknown", out
    assert out["text"] == ("I can't find a customer called 'Harbor'. Harbor is a tag (Project), not a customer: "
                           "list_tagged_lines shows its lines.")
    assert out["next_action"] == "add_customer"
    listed = door.act(eng, "list_customers", {"name_filter": "Harbor"}, owner)
    assert listed["kind"] == "read", listed
    assert listed["text"].split("\n")[-1] == "Harbor is a tag (Project), not a customer: list_tagged_lines shows its lines."


def test_a_customer_name_that_is_nowhere_says_nothing_of_tags(books):
    eng, owner = books
    out = door.act(eng, "record_payment", {"customer": "Zebulon", "amount": "10.00"}, owner)
    assert out["kind"] == "refusal" and out["text"] == "I can't find a customer called 'Zebulon'.", out
    listed = door.act(eng, "list_customers", {"name_filter": "Zebulon"}, owner)
    assert "tag" not in listed["text"]


def _journal(eng, owner, tags=None):
    return door.act(eng, "record_journal", {"lines": [
        {"account": "Rent", "debit": "40.00", **({"dimensions": tags} if tags else {})},
        {"account": "1100", "credit": "40.00"}]}, owner)


def test_books_without_tags_show_no_tag_row(books):
    eng, owner = books
    card = _journal(eng, owner)
    assert card["kind"] == "card", card
    assert values(card, "Tags") == []
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted" and "tag" not in posted["text"]
    assert text.TAGS in text.build(eng)


def test_a_card_without_the_tags_of_the_books_shows_a_row_and_the_answer_says_it(books):
    eng, owner = books
    _journal(eng, owner)  # a card alone uses no tag kind
    approve(eng, owner, "record_journal", {"lines": [
        {"account": "Rent", "debit": "10.00", "dimensions": {"Department": "North"}},
        {"account": "1100", "credit": "10.00"}]})
    card = _journal(eng, owner)
    assert values(card, "Tags") == ["None. These books tag lines with Department."]
    assert not any("This one has no" in w for w in card["warnings"])
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"].endswith(" It has no Department tag.")
    tagged = _journal(eng, owner, {"Project": "Harbor"})
    assert values(tagged, "Tags") == []


def test_two_kinds_in_use_are_both_named_in_the_row_and_in_the_answer(books):
    eng, owner = books
    approve(eng, owner, "record_journal", {"lines": [
        {"account": "Rent", "debit": "10.00", "dimensions": {"Department": "North"}},
        {"account": "1100", "credit": "10.00"}]})
    approve(eng, owner, "record_expense", {"account": "Rent", "amount": "5.00",
                                           "dimensions": {"Project": "Harbor"}})
    two = door.act(eng, "record_expense", {"account": "Rent", "amount": "5.00"}, owner)
    assert values(two, "Tags") == ["None. These books tag lines with Department and Project."]
    assert door.approve(eng, two["card_id"], two["digest"], owner)["text"].endswith(
        " It has no Department tag and no Project tag.")


def test_the_last_invoice_of_the_customer_had_a_tag_and_this_one_has_none(books):
    eng, owner = books
    approve(eng, owner, "create_invoice", {"customer": "Northwind Traders", "items": [
        {"item": "Copper Wire", "quantity": "1", "dimensions": {"Department": "North"}}]})
    card = door.act(eng, "create_invoice", {"customer": "Northwind Traders", "items": [
        {"item": "Steel Rod", "quantity": "1"}]}, owner)
    assert card["kind"] == "card", card
    assert "The last invoice for Northwind Traders had Department: North. This one has no Department tag." in \
        card["warnings"]
    assert values(card, "Tags") == ["None. These books tag lines with Department."]
    tagged = door.act(eng, "create_invoice", {"customer": "Northwind Traders", "items": [
        {"item": "Steel Rod", "quantity": "1", "dimensions": {"Department": "South"}}]}, owner)
    assert not any("This one has no" in w for w in tagged["warnings"]) and values(tagged, "Tags") == []


def test_the_last_bill_of_the_supplier_had_a_tag_and_this_one_has_none(books):
    eng, owner = books
    approve(eng, owner, "record_bill", {"supplier": "City Power", "lines": [
        {"account": "Electricity", "amount": "80.00", "dimensions": {"Project": "Harbor"}}]})
    card = door.act(eng, "record_bill", {"supplier": "City Power", "lines": [
        {"account": "Electricity", "amount": "90.00"}]}, owner)
    assert card["kind"] == "card", card
    assert "The last bill for City Power had Project: Harbor. This one has no Project tag." in card["warnings"]


def test_an_open_job_keeps_the_tag_row_back_while_the_warning_and_the_answer_still_speak(books):
    eng, owner = books
    approve(eng, owner, "create_invoice", {"customer": "Northwind Traders", "items": [
        {"item": "Copper Wire", "quantity": "1", "dimensions": {"Department": "North"}}]})
    approve(eng, owner, "switch_on_plugin", {"plugin": "projects"})
    approve(eng, owner, "add_account", {"name": "Consulting", "parent": "4000", "number": "4200"})
    approve(eng, owner, "add_project", {"name": "Pier", "customer": "Northwind Traders", "bill_rate": "120.00",
                                        "cost_rate": "40.00", "income_account": "4200"})
    card = door.act(eng, "create_invoice", {"customer": "Northwind Traders", "items": [
        {"item": "Steel Rod", "quantity": "1"}]}, owner)
    assert card["kind"] == "card", card
    assert len(values(card, "Job")) == 1 and values(card, "Tags") == []
    assert "The last invoice for Northwind Traders had Department: North. This one has no Department tag." in \
        card["warnings"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"].endswith(" It has no Department tag.")


def test_books_with_no_tag_kind_say_nothing_of_tags_to_the_model(empty_tag_books):
    eng, owner = empty_tag_books
    assert text.TAGS not in text.build(eng)
    card = _journal(eng, owner)
    assert card["kind"] == "card" and values(card, "Tags") == []
    approve(eng, owner, "add_dimension_kind", {"name": "Department"})
    assert text.TAGS in text.build(eng)


def test_two_tags_that_hold_the_name_are_both_named(books):
    eng, owner = books
    approve(eng, owner, "add_dimension_value", {"kind": "Department", "name": "Harbor East"})
    out = door.act(eng, "record_payment", {"customer": "Harbor", "amount": "10.00"}, owner)
    assert out["kind"] == "refusal" and out["code"] == "customer_unknown", out
    assert out["text"] == ("I can't find a customer called 'Harbor'. Harbor (Project) and Harbor East (Department) "
                           "are tags, not customers: list_tagged_lines shows their lines.")


SUPPLIER_TAG = "Harbor is a tag (Project), not a supplier: list_tagged_lines shows its lines."


def test_a_supplier_name_that_is_a_tag_says_so(books):
    eng, owner = books
    bill = door.act(eng, "record_bill", {"supplier": "Harbor", "lines": [
        {"account": "Electricity", "amount": "80.00"}]}, owner)
    assert bill["kind"] == "refusal" and bill["code"] == "supplier_unknown", bill
    assert bill["text"].endswith(" " + SUPPLIER_TAG)
    paid = door.act(eng, "pay_supplier", {"supplier": "Harbor", "amount": "10.00"}, owner)
    assert paid["kind"] == "refusal" and paid["code"] == "supplier_unknown", paid
    assert paid["text"] == "I can't find a supplier called Harbor. Add them first? " + SUPPLIER_TAG
    received = door.act(eng, "record_goods_received", {"supplier": "Harbor", "lines": [
        {"item": "Steel Rod", "quantity": "1", "rate": "5.00"}]}, owner)
    assert received["kind"] == "refusal" and received["code"] == "supplier_unknown", received
    assert received["text"] == "I can't find a supplier called Harbor. Add them first? " + SUPPLIER_TAG
    listed = door.act(eng, "list_suppliers", {"name_filter": "Harbor"}, owner)
    assert listed["kind"] == "read", listed
    assert listed["text"].split("\n")[-1] == SUPPLIER_TAG


def test_an_item_name_that_is_a_tag_says_so(books):
    eng, owner = books
    out = door.act(eng, "create_invoice", {"customer": "Northwind Traders", "items": [
        {"item": "Harbor", "quantity": "1"}]}, owner)
    assert out["kind"] == "refusal" and out["code"] == "item_unknown", out
    assert out["text"].endswith(" Harbor is a tag (Project), not an item: list_tagged_lines shows its lines.")

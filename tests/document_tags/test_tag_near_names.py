"""A customer, supplier or item name that the books do not hold, while no tag holds the words but one or two tags
have a near name, says so; the filter of a list also names a tag that holds the filter text."""
from __future__ import annotations

import pytest

from helpers import approve, make_books
from erpclaw_core import door


@pytest.fixture
def books(monkeypatch):
    yield from make_books(monkeypatch)


ONE = "A tag has a name like this: Harbor (Project). list_tagged_lines shows its lines."


def _filtered(eng, owner, said, what="customers"):
    out = door.act(eng, f"list_{what}", {"name_filter": said}, owner)
    assert out["kind"] == "read", out
    return out["text"].split("\n")[-1]


@pytest.mark.parametrize("said", ["Harbors", "Harbour", "Harbor Trust"])
def test_a_name_near_one_tag_names_the_tag(books, said):
    eng, owner = books
    out = door.act(eng, "record_payment", {"customer": said, "amount": "10.00"}, owner)
    assert out["kind"] == "refusal" and out["code"] == "customer_unknown", out
    assert out["text"] == f"I can't find a customer called '{said}'. {ONE}"
    assert _filtered(eng, owner, said) == ONE


def test_the_filter_also_names_a_tag_that_holds_the_text_but_a_name_does_not(books):
    eng, owner = books
    assert _filtered(eng, owner, "arb") == ONE
    assert _filtered(eng, owner, "arb", "suppliers") == ONE
    out = door.act(eng, "record_payment", {"customer": "arb", "amount": "10.00"}, owner)
    assert out["kind"] == "refusal" and "tag" not in out["text"], out
    bill = door.act(eng, "record_bill", {"supplier": "arb", "lines": [
        {"account": "Electricity", "amount": "80.00"}]}, owner)
    assert bill["kind"] == "refusal" and "tag" not in bill["text"], bill


def test_a_name_with_more_words_than_the_tag_is_near_for_a_name_and_for_a_filter(books):
    eng, owner = books
    said = "Harbor Foundation Trust"
    assert _filtered(eng, owner, said) == ONE
    out = door.act(eng, "record_payment", {"customer": said, "amount": "10.00"}, owner)
    assert out["text"] == f"I can't find a customer called '{said}'. {ONE}"


def test_a_name_that_is_near_no_tag_says_nothing_of_tags(books):
    eng, owner = books
    for said in ("Zebulon", "Hardware"):
        out = door.act(eng, "record_payment", {"customer": said, "amount": "10.00"}, owner)
        assert out["kind"] == "refusal" and "tag" not in out["text"], out
        assert "tag" not in _filtered(eng, owner, said)


def test_a_supplier_and_an_item_name_near_a_tag_say_so(books):
    eng, owner = books
    bill = door.act(eng, "record_bill", {"supplier": "Harbors", "lines": [
        {"account": "Electricity", "amount": "80.00"}]}, owner)
    assert bill["kind"] == "refusal" and bill["code"] == "supplier_unknown", bill
    assert bill["text"].endswith(" " + ONE)
    paid = door.act(eng, "pay_supplier", {"supplier": "Harbors", "amount": "10.00"}, owner)
    assert paid["kind"] == "refusal" and paid["text"].endswith(" " + ONE), paid
    received = door.act(eng, "record_goods_received", {"supplier": "Harbors", "lines": [
        {"item": "Steel Rod", "quantity": "1", "rate": "5.00"}]}, owner)
    assert received["kind"] == "refusal" and received["text"].endswith(" " + ONE), received
    out = door.act(eng, "create_invoice", {"customer": "Northwind Traders", "items": [
        {"item": "Harbors", "quantity": "1"}]}, owner)
    assert out["kind"] == "refusal" and out["code"] == "item_unknown", out
    assert out["text"].endswith(" " + ONE)


def test_two_near_tags_are_both_named_and_three_are_not(books):
    eng, owner = books
    approve(eng, owner, "add_dimension_value", {"kind": "Department", "name": "Harbur"})
    out = door.act(eng, "record_payment", {"customer": "Harbour", "amount": "10.00"}, owner)
    assert out["text"] == ("I can't find a customer called 'Harbour'. Two tags have names like this: "
                           "Harbor (Project) and Harbur (Department). list_tagged_lines shows their lines.")
    approve(eng, owner, "add_dimension_value", {"kind": "Department", "name": "Harbar"})
    out = door.act(eng, "record_payment", {"customer": "Harbxr", "amount": "10.00"}, owner)
    assert out["kind"] == "refusal" and "tag" not in out["text"], out


def test_a_tag_that_holds_the_words_still_wins_over_a_near_one(books):
    eng, owner = books
    approve(eng, owner, "add_dimension_value", {"kind": "Department", "name": "Harbors"})
    out = door.act(eng, "record_payment", {"customer": "Harbors", "amount": "10.00"}, owner)
    assert out["text"] == ("I can't find a customer called 'Harbors'. Harbors is a tag (Department), not a customer: "
                           "list_tagged_lines shows its lines.")


def test_a_frozen_tag_is_not_named(books):
    eng, owner = books
    approve(eng, owner, "freeze_dimension_value", {"kind": "Project", "value": "Harbor"})
    out = door.act(eng, "record_payment", {"customer": "Harbors", "amount": "10.00"}, owner)
    assert out["kind"] == "refusal" and "tag" not in out["text"], out

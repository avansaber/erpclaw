"""The item row of a sales card ends with the quantity in the other units of the item, and the card of a quote that
becomes an invoice says "No tax on any line." under the same condition as a new invoice.

Stark Manufacturing in USD (the books of test_bill_delivered_order). Plum Jam is kept by the "each" and bought in the
"crate 6"; Oat Bar is kept by the "each", bought in the "crate 6" and sold in the "pallet 40"; Gadget has no other unit.
Every card goes through the door, so the order of its amounts is checked.
"""
from __future__ import annotations

from decimal import Decimal

from erpclaw_core import door

from tests.sales_stock.test_bill_delivered_order import (ACME, _approve, _card, _post, _rows,
                                                         books)  # noqa: F401 (the books fixture)

D = Decimal


def _stocked(eng, owner) -> None:
    for size, name in ((6, "crate 6"), (40, "pallet 40")):
        _post(eng, owner, "add_unit", {"name": name, "category": "each", "factor": str(size)})
    for name, price in (("Plum Jam", "2.00"), ("Oat Bar", "1.50"), ("Gadget", "9.00")):
        _post(eng, owner, "add_item", {"name": name, "price": price, "unit": "each", "kind": "stock",
                                       "valuation_method": "moving_average"})
    _post(eng, owner, "set_item_units", {"item": "Plum Jam", "purchase_unit": "crate 6"})
    _post(eng, owner, "set_item_units", {"item": "Oat Bar", "purchase_unit": "crate 6", "sales_unit": "pallet 40"})
    _post(eng, owner, "record_opening_stock", {"lines": [
        {"item": name, "warehouse": "Main Warehouse", "quantity": "500", "rate": "1.00"}
        for name in ("Plum Jam", "Oat Bar", "Gadget")]})


def _items(card) -> list[str]:
    return [value for label, value in _rows(card) if label == "Item"]


def _figures(card, label: str = "Item") -> list[list[str]]:
    """The amounts that the door recorded for each row of this label, in the order of the text."""
    return [row["amounts"] for row in card["rows"] if row["label"] == label]


def test_the_item_row_of_an_invoice_ends_with_the_cases(books):
    eng, owner = books
    _stocked(eng, owner)
    card = _card(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Plum Jam", "quantity": 42}, {"item": "Plum Jam", "quantity": 45},
        {"item": "Plum Jam", "quantity": 4}, {"item": "Oat Bar", "quantity": 100},
        {"item": "Gadget", "quantity": 7}]})
    assert _items(card) == [
        "42 x Plum Jam @ 2.00 = 84.00 (7 crate 6)",
        "45 x Plum Jam @ 2.00 = 90.00 (7 crate 6 and 3 each)",
        "4 x Plum Jam @ 2.00 = 8.00 (less than one crate 6)",
        "100 x Oat Bar @ 1.50 = 150.00 (16 crate 6 and 4 each) (2 pallet 40 and 20 each)",
        "7 x Gadget @ 9.00 = 63.00"]
    assert _figures(card) == [["2.00", "84.00", "7"], ["2.00", "90.00", "7", "3"], ["2.00", "8.00"],
                              ["1.50", "150.00", "16", "4", "2", "20"], ["9.00", "63.00"]]
    # the rows are the rows of today: one row for each line, and the quantity, the price and the total as before
    assert len(_items(card)) == 5
    assert ["Total", "395.00 USD"] in _rows(card)
    posted = _approve(eng, owner, card)
    assert posted["data"]["total"] == "395.00"


def test_a_long_invoice_gets_no_row_more_for_the_cases(books):
    eng, owner = books
    _stocked(eng, owner)
    jam = _card(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Plum Jam", "quantity": 6, "rate": "2.00"} for _ in range(20)]})
    plain = _card(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Gadget", "quantity": 6, "rate": "2.00"} for _ in range(20)]})
    assert len(_items(jam)) == 20
    assert _figures(jam) == [["2.00", "12.00", "1"]] * 20
    assert all(row.endswith("(1 crate 6)") for row in _items(jam))
    assert len(jam["rows"]) == len(plain["rows"])


def test_the_item_row_of_an_order_and_of_its_change_ends_with_the_cases(books):
    eng, owner = books
    _stocked(eng, owner)
    card = _card(eng, owner, "create_sales_order", {"customer": ACME, "items": [
        {"item": "Plum Jam", "quantity": 13}, {"item": "Gadget", "quantity": 2}]})
    assert _items(card) == ["13 x Plum Jam @ 2.00 = 26.00 (2 crate 6 and 1 each)", "2 x Gadget @ 9.00 = 18.00"]
    assert _figures(card) == [["2.00", "26.00", "2", "1"], ["9.00", "18.00"]]
    number = _approve(eng, owner, card)["data"]["number"]
    changed = _card(eng, owner, "change_sales_order", {"order": number, "items": [
        {"item": "Plum Jam", "quantity": 18}, {"item": "Gadget", "quantity": 2}]})
    assert _items(changed) == ["18 x Plum Jam @ 2.00 = 36.00 (3 crate 6)",
                              "2 x Gadget @ 9.00 = 18.00"]
    assert _figures(changed) == [["2.00", "36.00", "3"], ["9.00", "18.00"]]


def test_the_credit_row_ends_with_the_cases(books):
    eng, owner = books
    _stocked(eng, owner)
    number = _approve(eng, owner, _card(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Plum Jam", "quantity": 30}], "submit": True}))["data"]["number"]
    card = _card(eng, owner, "create_credit_note", {"invoice": number, "items": [
        {"item": "Plum Jam", "quantity": 8}]})
    credit = [value for label, value in _rows(card) if label == "Credit"]
    assert credit == ["line 1: 8 x Plum Jam @ 2.00 = 16.00 (1 crate 6 and 2 each)"]
    assert _figures(card, "Credit") == [["2.00", "16.00", "1", "2"]]


def test_the_card_of_a_draft_that_is_submitted_ends_with_the_cases(books):
    eng, owner = books
    _stocked(eng, owner)
    number = _approve(eng, owner, _card(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Plum Jam", "quantity": 20}], "submit": False}))["data"]["number"]
    card = _card(eng, owner, "submit_invoice", {"invoice": number})
    assert _items(card) == ["20 x Plum Jam @ 2.00 = 40.00 (3 crate 6 and 2 each)"]
    assert _figures(card) == [["2.00", "40.00", "3", "2"]]


def _kept_by_the_dozen(eng, owner) -> None:
    _post(eng, owner, "add_unit", {"name": "piece", "category": "count", "factor": "1"})
    for name, size in (("dozen", 12), ("case 100", 100)):
        _post(eng, owner, "add_unit", {"name": name, "category": "count", "factor": str(size)})
    _post(eng, owner, "add_item", {"name": "Hen Egg", "price": "3.00", "unit": "dozen", "kind": "stock",
                                   "valuation_method": "moving_average"})
    _post(eng, owner, "set_item_units", {"item": "Hen Egg", "purchase_unit": "case 100"})
    _post(eng, owner, "record_opening_stock", {"lines": [
        {"item": "Hen Egg", "warehouse": "Main Warehouse", "quantity": "100", "rate": "1.00"}]})


def test_whole_cases_come_from_the_exact_factors_when_the_stock_unit_holds_more_than_one(books):
    eng, owner = books
    _kept_by_the_dozen(eng, owner)
    # 25 dozen are 300 pieces: exactly three cases of 100, with no rest
    card = _card(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Hen Egg", "quantity": 25}]})
    assert _items(card) == ["25 x Hen Egg @ 3.00 = 75.00 (3 case 100)"]
    assert _figures(card) == [["3.00", "75.00", "3"]]


def test_a_rest_with_no_exact_decimal_is_told_in_the_base_unit(books):
    eng, owner = books
    _kept_by_the_dozen(eng, owner)
    # 24 dozen are 288 pieces: two cases of 100 and 88 pieces, which is 7.333... dozen
    card = _card(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Hen Egg", "quantity": 24}]})
    assert _items(card) == ["24 x Hen Egg @ 3.00 = 72.00 (2 case 100 and 88 piece)"]
    assert _figures(card) == [["3.00", "72.00", "2", "88"]]
    # a rest that ends in the stock unit stays in it: 26 dozen are 312 pieces, 3 cases and 1 dozen
    card = _card(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Hen Egg", "quantity": 26}]})
    assert _items(card) == ["26 x Hen Egg @ 3.00 = 78.00 (3 case 100 and 1 dozen)"]


def test_a_rest_that_is_not_exact_in_any_unit_gives_no_words():
    from erpclaw_core.units import _case_words as _words

    dozen = {"name": "dozen", "factor": D(12)}
    case = {"name": "case 100", "factor": D(100)}
    assert _words(dozen, D(24), case, None) is None
    assert _words(dozen, D(24), case, dozen) is None  # the base unit is the stock unit itself: nothing better
    assert _words(dozen, D(24), case, {"name": "piece", "factor": D(1)}) == (
        "(2 case 100 and 88 piece)", ["2", "88"])


def test_the_invoice_of_a_quote_says_no_tax_on_any_line_when_the_books_work_out_tax(books):
    eng, owner = books
    # the tax app is on, and the books name no tax at all
    quote = _approve(eng, owner, _card(eng, owner, "create_estimate", {
        "customer": ACME, "items": [{"item": "Copper Wire", "quantity": 2}]}))["data"]["number"]
    card = _card(eng, owner, "convert_estimate", {"estimate": quote})
    assert ["Tax", "No tax on any line."] in _rows(card)
    invoice = _card(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Copper Wire", "quantity": 2}]})
    assert [r for r in _rows(card) if r[0] == "Tax"] == [r for r in _rows(invoice) if r[0] == "Tax"]

"""A delivery of an order and a return of a delivery whose line names no unit get the unit warning when the order line
(for a return, what the delivery brought) was whole cases and the count, read as cases, fits what is left: it is
less than what is left and not whole cases, or it is all of it. The card then asks, also within the owner's posting
limit. A delivery of the rest, a return of everything, a line said in a unit and a delivery against a pick never
warn, and a delivery that stays quiet posts within the limit as before.

Stark Manufacturing in USD (the books of test_bill_delivered_order). Pear Chutney is kept by the "each" and bought in
the "case 16", with 5000 on hand at 1.00 each, so a delivery's value is its count and stays within the limit of
500.00. Each count is worked out from the factor and the order's count.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_sales import tables as sales_t

from tests.sales_stock.test_bill_delivered_order import (ACME, _approve, _card, _on_hand, _post,
                                                         books)  # noqa: F401 (the books fixture)
from tests.sales_stock.test_sale_unit_doubts import CHUTNEY, _count_words, _units_row, _warnings
from tests.sales_stock.test_sale_units import CASE, FACTOR, START, _stocked
from tests.sales_stock.test_second_issue_asks import _limit, _within

D = Decimal
ONE = "Check the unit of line 1: see the warnings."


def _order(eng, owner, count) -> str:
    return _post(eng, owner, "create_sales_order", {"customer": ACME, "items": [
        {"item": CHUTNEY, "quantity": str(count)}]})["data"]["number"]


def _lines(*lines) -> list[dict]:
    return [{"item": CHUTNEY, "quantity": str(q), **more} for q, more in lines]


def _delivery(eng, owner, order: str, *lines) -> dict:
    """The delivery's answer at the door: a card, or what posted within the limit."""
    return door.act(eng, "deliver_order", {"order": order, "items": _lines(*lines)}, owner)


def _delivered_count(eng, number: str) -> Decimal:
    d, line = sales_t.delivery, sales_t.delivery_line
    with eng.connect() as conn:
        rows = conn.execute(select(line.c.quantity).join(d, d.c.id == line.c.delivery_id).where(
            d.c.number == number)).scalars().all()
    return sum((D(q) for q in rows), D(0))


# ---------------------------------------------------------------- a delivery

def test_a_few_pieces_of_an_order_of_whole_cases_ask_within_the_limit_and_the_yes_after_another_sale_posts_them(books):
    eng, owner = books
    _stocked(eng, owner)
    order = _order(eng, owner, 10 * FACTOR)
    _limit(eng, owner)
    card = _delivery(eng, owner, order, (5, {}))
    assert card["kind"] == "card", card
    assert _warnings(card) == [_count_words(5)]
    assert _units_row(card) == [ONE]
    # another sale of the item (an order of another customer, which moves no stock) posts meanwhile; the card stays
    # the same and its Yes posts the count it showed
    _within(eng, owner, "create_sales_order", {"customer": "Hooli", "items": [{"item": CHUTNEY, "quantity": str(2 * FACTOR)}]})
    number = _approve(eng, owner, card)["data"]["number"]
    assert _delivered_count(eng, number) == 5
    assert _on_hand(eng, CHUTNEY)[0] == START - 5


def test_a_count_said_in_a_unit_and_the_rest_post_within_the_limit_without_a_warning(books):
    eng, owner = books
    _stocked(eng, owner)
    order = _order(eng, owner, 10 * FACTOR)
    _limit(eng, owner)
    assert _warnings(_card(eng, owner, "deliver_order", {"order": order, "items": _lines((5, {}))})) == [
        _count_words(5)]
    out = _within(eng, owner, "deliver_order", {"order": order, "items": _lines((5, {"unit": CASE}))})
    assert _delivered_count(eng, out["data"]["number"]) == 5 * FACTOR
    out = _within(eng, owner, "deliver_order", {"order": order})
    assert _delivered_count(eng, out["data"]["number"]) == 5 * FACTOR
    assert _on_hand(eng, CHUTNEY)[0] == START - 10 * FACTOR


def test_a_count_that_read_as_cases_is_all_that_is_left_warns_also_when_it_is_whole_cases(books):
    eng, owner = books
    _stocked(eng, owner)
    order = _order(eng, owner, FACTOR * FACTOR)
    _limit(eng, owner)
    card = _delivery(eng, owner, order, (FACTOR, {}))
    assert card["kind"] == "card", card
    assert _warnings(card) == [_count_words(FACTOR)]
    assert _units_row(card) == [ONE]
    # one case goes out; the same count read as cases is now more than is left, so it stays quiet
    _within(eng, owner, "deliver_order", {"order": order, "items": _lines((1, {"unit": CASE}))})
    out = _within(eng, owner, "deliver_order", {"order": order, "items": _lines((FACTOR, {}))})
    assert _delivered_count(eng, out["data"]["number"]) == FACTOR


def test_an_order_that_is_not_whole_cases_gets_no_warning(books):
    eng, owner = books
    _stocked(eng, owner)
    whole, loose = _order(eng, owner, 3 * FACTOR), _order(eng, owner, 3 * FACTOR + 2)
    _limit(eng, owner)
    # three pieces read as three cases are all that is left of the order of three cases: it warns
    assert _warnings(_card(eng, owner, "deliver_order", {"order": whole, "items": _lines((3, {}))})) == [
        _count_words(3)]
    out = _within(eng, owner, "deliver_order", {"order": loose, "items": _lines((3, {}))})
    assert _delivered_count(eng, out["data"]["number"]) == 3


def test_the_second_line_of_one_item_counts_with_what_the_first_one_left(books):
    eng, owner = books
    _stocked(eng, owner)
    order = _order(eng, owner, 10 * FACTOR)
    _limit(eng, owner)
    first = 9 * FACTOR  # whole cases, and as cases far more than is left: quiet
    card = _delivery(eng, owner, order, (first, {}), (1, {}))
    assert card["kind"] == "card", card
    # one case is left after the first line, and the second line read as cases is all of it
    assert _units_row(card) == ["Check the unit of line 2: see the warnings."]
    assert _warnings(card) == [_count_words(1), _count_words(first)]
    # two read as cases are more than the one case left: quiet
    out = _within(eng, owner, "deliver_order", {"order": order, "items": _lines((first, {}), (2, {}))})
    assert _delivered_count(eng, out["data"]["number"]) == first + 2


def test_an_order_of_two_lines_of_one_item_reads_all_the_open_lines_not_the_first(books):
    eng, owner = books
    _stocked(eng, owner)
    two = _post(eng, owner, "create_sales_order", {"customer": ACME, "items": [
        {"item": CHUTNEY, "quantity": str(FACTOR)}, {"item": CHUTNEY, "quantity": str(FACTOR)}]})["data"]["number"]
    _limit(eng, owner)
    # two read as cases are 2 cases, all that the two lines have left: it warns (the first line alone has 1 case)
    card = _delivery(eng, owner, two, (2, {}))
    assert card["kind"] == "card", card
    assert _warnings(card) == [_count_words(2)]
    assert _units_row(card) == [ONE]
    # after the first line is delivered whole, the second is the only open line, and the same count is more than
    # is left: quiet, as on an order of one line
    _within(eng, owner, "deliver_order", {"order": two, "items": _lines((1, {"unit": CASE}))})
    out = _within(eng, owner, "deliver_order", {"order": two, "items": _lines((2, {}))})
    assert _delivered_count(eng, out["data"]["number"]) == 2


def test_a_whole_case_line_beside_a_loose_line_of_one_item_warns_as_its_first_line_alone_does(books):
    eng, owner = books
    _stocked(eng, owner)
    mixed = _post(eng, owner, "create_sales_order", {"customer": ACME, "items": [
        {"item": CHUTNEY, "quantity": str(2 * FACTOR)}, {"item": CHUTNEY, "quantity": "5"}]})["data"]["number"]
    _limit(eng, owner)
    # all the open lines together are not whole cases, but the first line is: 2 read as cases are all of it, and
    # 1 read as a case is less than it and not whole cases
    for count in (2, 1):
        card = _delivery(eng, owner, mixed, (count, {}))
        assert card["kind"] == "card", card
        assert _warnings(card) == [_count_words(count)]
        assert _units_row(card) == [ONE]


# ---------------------------------------------------------------- a return of a delivery

def test_a_return_of_a_few_pieces_of_a_delivery_of_whole_cases_warns_and_a_whole_case_and_everything_stay_quiet(
        books):
    eng, owner = books
    _stocked(eng, owner)
    order = _order(eng, owner, 10 * FACTOR)
    delivery = _post(eng, owner, "deliver_order", {"order": order})["data"]["number"]
    _limit(eng, owner)
    card = door.act(eng, "record_sales_return", {"delivery": delivery, "items": _lines((5, {}))}, owner)
    assert card["kind"] == "card", card
    assert _warnings(card) == [_count_words(5)]
    assert _units_row(card) == [ONE]
    _approve(eng, owner, card)
    _within(eng, owner, "record_sales_return", {"delivery": delivery, "items": _lines((FACTOR, {}))})
    _within(eng, owner, "record_sales_return", {"delivery": delivery, "everything": True})
    assert _on_hand(eng, CHUTNEY)[0] == START


def test_a_return_said_in_a_unit_posts_within_the_limit(books):
    eng, owner = books
    _stocked(eng, owner)
    order = _order(eng, owner, 10 * FACTOR)
    delivery = _post(eng, owner, "deliver_order", {"order": order})["data"]["number"]
    _limit(eng, owner)
    assert _warnings(_card(eng, owner, "record_sales_return", {"delivery": delivery, "items": _lines((5, {}))})) == [
        _count_words(5)]
    _within(eng, owner, "record_sales_return", {"delivery": delivery, "items": _lines((5, {"unit": CASE}))})
    assert _on_hand(eng, CHUTNEY)[0] == START - 5 * FACTOR


# ---------------------------------------------------------------- a pick

def test_a_delivery_against_a_pick_gets_no_warning(books):
    eng, owner = books
    _stocked(eng, owner)
    _post(eng, owner, "switch_on_plugin", {"plugin": "warehouse"})
    order = _order(eng, owner, 10 * FACTOR)
    pick = _post(eng, owner, "make_pick_list", {"order": order})["data"]["number"]
    left = 10 * FACTOR - 5
    _post(eng, owner, "confirm_pick", {"pick": pick, "short": [{"item": CHUTNEY, "quantity": str(left)}]})
    _limit(eng, owner)
    # the same count without the pick warns
    assert _warnings(_card(eng, owner, "deliver_order", {"order": order, "items": _lines((5, {}))})) == [
        _count_words(5)]
    out = _within(eng, owner, "deliver_order", {"order": order, "pick": pick, "items": _lines((5, {}))})
    assert _delivered_count(eng, out["data"]["number"]) == 5

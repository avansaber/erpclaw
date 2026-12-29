"""A quote line can name the unit its count and its price are in, as a sale line does: the engine works out the count in
stock units and the price of one stock unit once, the quote keeps them, and every amount comes from them. A line with
no unit and a count or a price that looks like cases gets the warning of the sales app, and the card asks.

Stark Manufacturing in USD (the books of test_bill_delivered_order). Pear Chutney is kept by the "each" and bought in
the "pack 7"; each test sets the count, the unit factor and the price itself and works the expected count and amount
out from them. Each card goes through the door, so the order of its amounts is checked, and each is approved: the
amount the quote keeps must be said count x said price.
"""
from __future__ import annotations

import json
from decimal import ROUND_HALF_UP, Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.money import fmt, fmt_rate
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_sales_quotes import tables as q

from tests.sales_stock.test_bill_delivered_order import (ACME, _approve, _card, _on_hand, _post, _refused, _rows,
                                                         books)  # noqa: F401 (the books fixture)
from tests.sales_stock.test_sale_unit_doubts import _units_row, _warnings

D = Decimal
FACTOR = 7           # each in one pack
LIST = D("1.30")     # the list price of one each
START = D("3000")    # each on hand
CASE = f"pack {FACTOR}"
CHUTNEY = "Pear Chutney"


def _stocked(eng, owner, *, sold_in_cases: bool = False) -> None:
    _post(eng, owner, "add_unit", {"name": CASE, "category": "each", "factor": str(FACTOR)})
    _post(eng, owner, "add_unit", {"name": "kg", "category": "weight", "factor": "1"})
    _post(eng, owner, "add_item", {"name": CHUTNEY, "price": str(LIST), "unit": "each", "kind": "stock",
                                   "valuation_method": "moving_average"})
    units = {"item": CHUTNEY, "purchase_unit": CASE}
    if sold_in_cases:
        units["sales_unit"] = CASE
    _post(eng, owner, "set_item_units", units)
    _post(eng, owner, "record_opening_stock", {"lines": [
        {"item": CHUTNEY, "warehouse": "Main Warehouse", "quantity": str(START), "rate": "1.00"}]})


def _items(card, label: str = "Item") -> list[str]:
    return [value for lb, value in _rows(card) if lb == label]


def _figures(card, label: str = "Item") -> list[list[str]]:
    return [row["amounts"] for row in card["rows"] if row["label"] == label]


def _kept(case_price: Decimal, count: Decimal) -> tuple[Decimal, Decimal]:
    """What the books keep for a count of packs at a price of one pack: the price of one each at 4 places, and the
    amount that count of each comes to at that price."""
    rate = (case_price / FACTOR).quantize(D("0.0001"), ROUND_HALF_UP)
    return rate, (count * FACTOR * rate).quantize(D("0.01"), ROUND_HALF_UP)


def _count_words(count) -> str:
    return (f"Check the unit of {CHUTNEY}: no unit was sent, so this is {count} each. "
            f"{count} {CASE} is {D(count) * FACTOR:f} each.")


def _quote_card(eng, owner, *lines, action="create_estimate", **more) -> dict:
    fields = {"items": [{"item": CHUTNEY, "quantity": str(q), **extra} for q, extra in lines], **more}
    if action == "create_estimate":
        fields["customer"] = ACME
    return _card(eng, owner, action, fields)


def _class_of(eng, card) -> str | None:
    """The policy class the stored card names (the card's own: a warning made it ask), or None."""
    with eng.connect() as conn:
        stored = conn.execute(select(m.approval.c.card_json).where(m.approval.c.id == card["card_id"])).scalar_one()
    return json.loads(stored).get("policy_class")


def _stored(eng, number: str) -> tuple[dict, list[dict]]:
    with eng.connect() as conn:
        est = conn.execute(select(q.estimate).where(q.estimate.c.number == number)).mappings().one()
        lines = conn.execute(select(q.estimate_line).where(q.estimate_line.c.estimate_id == est["id"]).order_by(
            q.estimate_line.c.line_no)).mappings().all()
    return dict(est), [dict(r) for r in lines]


# ---------------------------------------------------------------- the amount proof: create_estimate

def test_a_quote_in_cases_keeps_the_said_count_times_the_said_price(books):
    eng, owner = books
    _stocked(eng, owner)
    count, case_price = D("6"), D("10.50")
    pieces, amount = count * FACTOR, count * case_price
    card = _quote_card(eng, owner, (count, {"unit": "pack", "rate": str(case_price)}))
    piece_price = case_price / FACTOR
    assert _items(card) == [f"{pieces:f} x {CHUTNEY} @ {fmt_rate(piece_price)} = {fmt(amount)} "
                            f"({count:f} {CASE} at {fmt_rate(case_price)})"]
    assert _figures(card) == [[f"{piece_price:.2f}", f"{amount:.2f}", f"{count:f}", f"{case_price:.2f}"]]
    assert ["Total", f"{fmt(amount)} USD"] in _rows(card)
    assert _warnings(card) == [] and _units_row(card) == []
    est, lines = _stored(eng, _approve(eng, owner, card)["data"]["number"])
    assert [(D(ln["quantity"]), D(ln["rate"]), D(ln["amount"])) for ln in lines] == [(pieces, piece_price, amount)]
    assert D(est["total"]) == amount == count * case_price
    assert _on_hand(eng, CHUTNEY)[0] == START  # a quote moves no stock


def test_a_quote_in_cases_with_no_price_takes_the_list_price_of_one_each(books):
    eng, owner = books
    _stocked(eng, owner)
    count = D("3")
    pieces, amount = count * FACTOR, count * FACTOR * LIST
    card = _quote_card(eng, owner, (count, {"unit": CASE}))
    assert _items(card) == [f"{pieces:f} x {CHUTNEY} @ {fmt_rate(LIST)} = {fmt(amount)} "
                            f"({count:f} {CASE} at {fmt_rate(LIST * FACTOR)})"]
    assert _figures(card) == [[f"{LIST:.2f}", f"{amount:.2f}", f"{count:f}", f"{LIST * FACTOR:.2f}"]]
    est, lines = _stored(eng, _approve(eng, owner, card)["data"]["number"])
    assert [(D(ln["quantity"]), D(ln["rate"]), D(ln["amount"])) for ln in lines] == [(pieces, LIST, amount)]
    assert D(est["total"]) == amount


def test_a_case_price_that_needs_more_places_is_exact_or_refused_with_both_amounts(books):
    eng, owner = books
    _stocked(eng, owner)
    # 3 packs at 9.99 come to 29.97; one each at 4 places is 1.4271, and 21 x 1.4271 gives 29.97 too: kept
    count, case_price = D("3"), D("9.99")
    rate, books_amount = _kept(case_price, count)
    assert books_amount == count * case_price
    card = _quote_card(eng, owner, (count, {"unit": CASE, "rate": str(case_price)}))
    assert _items(card)[0].startswith(f"21 x {CHUTNEY} @ {fmt_rate(rate)} = {fmt(books_amount)} (3 {CASE} at 9.99)")
    est, lines = _stored(eng, _approve(eng, owner, card)["data"]["number"])
    assert D(est["total"]) == D(lines[0]["amount"]) == count * case_price
    # 40 packs at 9.99 come to 399.60, and 280 x 1.4271 gives 399.59: refused, never kept some cents wrong
    count = D("40")
    rate, books_amount = _kept(case_price, count)
    assert books_amount != count * case_price
    out = _refused(eng, owner, "create_estimate", {"customer": ACME, "items": [
        {"item": CHUTNEY, "quantity": str(count), "unit": CASE, "rate": str(case_price)}]})
    assert out["code"] == "unit_price_not_exact" and out["field"] == "items.0.rate"
    assert out["text"] == (f"40 {CASE} at 9.99 come to {fmt(count * case_price)}. The books keep the price of one "
                           f"each with 4 places, {fmt_rate(rate)}, and that gives {fmt(books_amount)}. "
                           "Give the price of one each.")


def test_an_unknown_unit_or_one_of_another_kind_asks_on_the_field_of_its_line(books):
    eng, owner = books
    _stocked(eng, owner)
    out = _refused(eng, owner, "create_estimate", {"customer": ACME, "items": [
        {"item": CHUTNEY, "quantity": "1"}, {"item": CHUTNEY, "quantity": "2", "unit": "pallet"}]})
    assert out["code"] == "unit_unknown" and out["field"] == "items.1.unit"
    out = _refused(eng, owner, "create_estimate", {"customer": ACME, "items": [
        {"item": CHUTNEY, "quantity": "2", "unit": "kg"}]})
    assert out["code"] == "unit_wrong_category" and out["field"] == "items.0.unit"


def test_a_count_with_no_exact_stock_count_is_refused(books):
    eng, owner = books
    _post(eng, owner, "add_unit", {"name": "piece", "category": "count", "factor": "1"})
    _post(eng, owner, "add_unit", {"name": "trio", "category": "count", "factor": "3"})
    _post(eng, owner, "add_item", {"name": "Quail Egg", "price": "3.00", "unit": "trio", "kind": "stock",
                                   "valuation_method": "moving_average"})
    out = _refused(eng, owner, "create_estimate", {"customer": ACME, "items": [
        {"item": "Quail Egg", "quantity": "1", "unit": "piece"}]})
    assert out["code"] == "unit_not_exact" and out["field"] == "items.0.quantity"
    assert out["text"] == "1 piece of Quail Egg is not an exact number of trio. Give the quantity in trio."


def test_a_unit_the_item_keeps_changes_nothing(books):
    eng, owner = books
    _stocked(eng, owner)
    plain = _quote_card(eng, owner, (10, {}))
    each = _quote_card(eng, owner, (10, {"unit": "each"}))
    assert _items(plain) == _items(each) == [f"10 x {CHUTNEY} @ {fmt_rate(LIST)} = {fmt(10 * LIST)}"]
    assert _figures(plain) == _figures(each)
    est, lines = _stored(eng, _approve(eng, owner, each)["data"]["number"])
    assert (D(lines[0]["quantity"]), D(lines[0]["rate"]), D(lines[0]["amount"])) == (D(10), LIST, 10 * LIST)


# ---------------------------------------------------------------- the amount proof: change_estimate

def test_a_changed_quote_in_cases_keeps_the_said_count_times_the_said_price(books):
    eng, owner = books
    _stocked(eng, owner)
    number = _approve(eng, owner, _quote_card(eng, owner, (1, {})))["data"]["number"]
    count, case_price = D("4"), D("9.80")
    pieces, amount = count * FACTOR, count * case_price
    card = _quote_card(eng, owner, (count, {"unit": "pack", "rate": str(case_price)}), action="change_estimate",
                       estimate=number)
    piece_price = case_price / FACTOR
    assert _items(card) == [f"{pieces:f} x {CHUTNEY} @ {fmt_rate(piece_price)} = {fmt(amount)} "
                            f"({count:f} {CASE} at {fmt_rate(case_price)})"]
    assert _figures(card) == [[f"{piece_price:.2f}", f"{amount:.2f}", f"{count:f}", f"{case_price:.2f}"]]
    _approve(eng, owner, card)
    est, lines = _stored(eng, number)
    assert [(D(ln["quantity"]), D(ln["rate"]), D(ln["amount"])) for ln in lines] == [(pieces, piece_price, amount)]
    assert D(est["total"]) == amount


def test_a_changed_quote_with_no_price_takes_the_list_price_and_keeps_its_lines_when_none_are_sent(books):
    eng, owner = books
    _stocked(eng, owner)
    number = _approve(eng, owner, _quote_card(eng, owner, (2, {"unit": CASE})))["data"]["number"]
    card = _quote_card(eng, owner, (5, {"unit": CASE}), action="change_estimate", estimate=number)
    amount = D(5) * FACTOR * LIST
    assert _items(card) == [f"{5 * FACTOR} x {CHUTNEY} @ {fmt_rate(LIST)} = {fmt(amount)} "
                            f"(5 {CASE} at {fmt_rate(LIST * FACTOR)})"]
    _approve(eng, owner, card)
    assert D(_stored(eng, number)[0]["total"]) == amount
    # a change that sends no lines keeps the stored ones, in stock units, and warns of nothing
    kept = _card(eng, owner, "change_estimate", {"estimate": number, "valid_days": 20})
    assert _items(kept) == [f"{5 * FACTOR} x {CHUTNEY} @ {fmt_rate(LIST)} = {fmt(amount)}"]
    assert _warnings(kept) == [] and _units_row(kept) == []


def test_a_quote_in_cases_converts_to_an_invoice_of_the_same_amount_and_the_same_pieces(books):
    eng, owner = books
    _stocked(eng, owner)
    count, case_price = D("2"), D("10.50")
    number = _approve(eng, owner, _quote_card(eng, owner, (count, {"unit": CASE, "rate": str(case_price)})))[
        "data"]["number"]
    posted = _post(eng, owner, "convert_estimate", {"estimate": number})
    assert D(_stored(eng, number)[0]["total"]) == count * case_price
    assert _on_hand(eng, CHUTNEY)[0] == START - count * FACTOR
    assert fmt(count * case_price) in posted["text"]


# ---------------------------------------------------------------- the warning

def test_a_quote_line_with_no_unit_and_a_count_of_cases_warns_and_the_card_asks(books):
    eng, owner = books
    _stocked(eng, owner, sold_in_cases=True)
    card = _quote_card(eng, owner, (10, {}))
    assert _warnings(card) == [_count_words(10)]
    assert _units_row(card) == ["Check the unit of line 1: see the warnings."]
    assert [r["amounts"] for r in card["rows"] if r["label"] == "Item"] == [[f"{LIST:.2f}", f"{10 * LIST:.2f}"]]
    assert ["Total", f"{fmt(10 * LIST)} USD"] in _rows(card)
    assert _class_of(eng, card) == "ask"
    quiet = _quote_card(eng, owner, (FACTOR, {}))  # exactly one case
    assert _warnings(quiet) == [] and _units_row(quiet) == [] and _class_of(eng, quiet) is None
    each = _quote_card(eng, owner, (10, {"unit": "each"}))  # each sent: really pieces, no warning about the count
    assert _warnings(each) == [] and _units_row(each) == [] and _class_of(eng, each) is None


def test_the_units_row_of_a_quote_holds_no_figure_of_its_own(books):
    eng, owner = books
    _stocked(eng, owner, sold_in_cases=True)
    card = _quote_card(eng, owner, (10, {}), (FACTOR, {}), (5, {}))
    rows = [r for r in card["rows"] if r["label"] == "Units"]
    assert len(rows) == 1 and not rows[0].get("amounts")
    assert rows[0]["value"] == "Check the units of lines 1 and 3: see the warnings."
    assert _warnings(card) == [_count_words(10), _count_words(5), _count_words(FACTOR)]


def test_a_price_taken_for_one_each_that_fits_a_case_warns_on_the_price_of_a_quote(books):
    eng, owner = books
    _stocked(eng, owner)
    case = LIST * FACTOR
    card = _quote_card(eng, owner, (3 * FACTOR, {"rate": "5.00"}))  # 5.00 for one each: a price of a pack
    assert _warnings(card) == [f"Check the price of {CHUTNEY}: 5.00 is taken for one each. The list price is "
                               f"{fmt_rate(LIST)} for one each and {case:.2f} for one {CASE}."]
    assert _units_row(card) == ["Check the unit of line 1: see the warnings."]
    sent = _quote_card(eng, owner, (10, {"unit": CASE, "rate": str(LIST)}))
    assert _warnings(sent) == [f"Check the price of {CHUTNEY}: {fmt_rate(LIST)} is taken for one {CASE}. The list "
                               f"price is {fmt_rate(LIST)} for one each and {case:.2f} for one {CASE}."]
    assert _warnings(_quote_card(eng, owner, (10, {"unit": CASE, "rate": f"{case:.2f}"}))) == []
    assert _warnings(_quote_card(eng, owner, (3 * FACTOR, {"rate": f"{LIST * D('1.5'):.2f}"}))) == []  # exactly 150%


def test_a_changed_quote_warns_of_a_line_with_no_unit(books):
    eng, owner = books
    _stocked(eng, owner, sold_in_cases=True)
    number = _approve(eng, owner, _quote_card(eng, owner, (FACTOR, {})))["data"]["number"]
    card = _quote_card(eng, owner, (10, {}), action="change_estimate", estimate=number)
    assert _warnings(card) == [_count_words(10)]
    assert _units_row(card) == ["Check the unit of line 1: see the warnings."]
    assert _class_of(eng, card) == "ask"
    assert _class_of(eng, _quote_card(eng, owner, (3 * FACTOR, {}), action="change_estimate", estimate=number)) is None


def test_what_the_warning_reads_keeps_no_card_waiting(books):
    eng, owner = books
    _stocked(eng, owner)
    card = _quote_card(eng, owner, (FACTOR + 1, {}))  # a first sale of the item: in doubt
    assert _warnings(card) == [_count_words(FACTOR + 1)]
    # an order of the item is a sale too: now the item was sold before, and the same count is no longer in doubt
    _post(eng, owner, "create_sales_order", {"customer": "Hooli", "items": [{"item": CHUTNEY, "quantity": "5"}]})
    assert _warnings(_quote_card(eng, owner, (FACTOR + 1, {}))) == []
    number = _approve(eng, owner, card)["data"]["number"]  # the Yes still works, with the same amount
    assert D(_stored(eng, number)[0]["total"]) == (FACTOR + 1) * LIST


def test_a_card_without_a_warning_does_not_turn_into_an_asking_card_at_the_yes(books):
    eng, owner = books
    _stocked(eng, owner)
    card = _quote_card(eng, owner, (FACTOR - 1, {}))  # no doubt
    assert _warnings(card) == [] and _class_of(eng, card) is None
    _post(eng, owner, "create_sales_order", {"customer": ACME, "items": [{"item": CHUTNEY, "quantity": str(FACTOR)}]})
    # now the item goes out in whole cases, and the same count would be in doubt
    assert _units_row(_quote_card(eng, owner, (FACTOR - 1, {}))) == ["Check the unit of line 1: see the warnings."]
    number = _approve(eng, owner, card)["data"]["number"]
    assert D(_stored(eng, number)[0]["total"]) == (FACTOR - 1) * LIST


def test_without_the_sales_app_a_quote_in_cases_still_works_and_warns_of_nothing(books):
    eng, owner = books
    _stocked(eng, owner, sold_in_cases=True)
    _post(eng, owner, "switch_off_plugin", {"plugin": "sales_documents"})  # it needs the sales app
    _post(eng, owner, "switch_off_plugin", {"plugin": "sales"})
    card = _quote_card(eng, owner, (10, {}))  # a count that the sales app would warn of
    assert _warnings(card) == [] and _units_row(card) == [] and _class_of(eng, card) is None
    count, case_price = D("2"), D("10.50")
    card = _quote_card(eng, owner, (count, {"unit": CASE, "rate": str(case_price)}))
    assert _items(card) == [f"{count * FACTOR:f} x {CHUTNEY} @ {fmt_rate(case_price / FACTOR)} = "
                            f"{fmt(count * case_price)} ({count:f} {CASE} at {fmt_rate(case_price)})"]
    est, lines = _stored(eng, _approve(eng, owner, card)["data"]["number"])
    assert D(est["total"]) == D(lines[0]["amount"]) == count * case_price


# ---------------------------------------------------------------- the words of the fields

QUOTE_UNIT = ("The unit that the quantity and the price are in, as the owner said it, e.g. case. Leave it out only "
              "when the owner named no unit.")
QUOTE_QUANTITY = "How many, exactly as the owner said, in the unit of the line."
QUOTE_RATE = ("Only when the owner said a price: that price for one of the line's unit, as decimal text, e.g. "
              "120.00. Else leave it out; the item's own price is used.")


@pytest.mark.parametrize("action, call, stored", [
    ("create_estimate", {"customer": "Birch Cafe", "items": [{"item": "Plum Jam", "quantity": "2"}]},
     {"customer": "Birch Cafe", "items": [{"item": "Plum Jam", "quantity": "2", "rate": None}],
      "valid_days": None, "valid_till": None, "notes": None}),
    ("change_estimate", {"estimate": "EST-0001", "items": [{"item": "Plum Jam", "quantity": "2"}]},
     {"estimate": "EST-0001", "items": [{"item": "Plum Jam", "quantity": "2", "rate": None}],
      "valid_days": None, "valid_till": None, "notes": None, "status": None}),
])
def test_each_quote_tool_offers_the_unit_of_a_line_with_its_words(action, call, stored):
    load_plugins()
    contract = REGISTRY.contracts[action]
    schema = contract.tool_schema()["function"]
    line = schema["parameters"]["properties"]["items"]["items"]
    assert line["properties"]["unit"]["description"] == QUOTE_UNIT
    assert "unit" not in line.get("required", [])
    assert line["properties"]["quantity"]["description"] == QUOTE_QUANTITY
    assert line["properties"]["rate"]["description"] == QUOTE_RATE
    assert "convert" not in json.dumps(schema).lower()
    # a call with no unit stores what it stored before; a call with one keeps the unit for the recheck
    assert contract.input_model.model_validate(call).model_dump(mode="json") == stored
    said = {**call, "items": [{**call["items"][0], "unit": "case"}]}
    assert contract.input_model.model_validate(said).model_dump(mode="json")["items"][0]["unit"] == "case"

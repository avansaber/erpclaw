"""A sale line with no unit whose count or price looks like cases gets a warning, and the card asks, also within the
owner's posting limit. Each point of the rule is tested on the books, with the nearest case that must stay quiet.

Stark Manufacturing in USD (the books of test_bill_delivered_order). Pear Chutney is kept by the "each" and bought in
the "case 16" at a list price of 1.85 for one each; each test sets the history it needs by posting sales.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import func, select

from erpclaw_core import door
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY, call_service
from erpclaw_core.masters import find_customer, find_item
from erpclaw_sales import tables as sales_t

from tests.sales_stock.test_bill_delivered_order import (ACME, _approve, _card, _post, _refused, _rows,
                                                         books)  # noqa: F401 (the books fixture)
from tests.sales_stock.test_sale_units import CASE, FACTOR, LIST, _invoice_line, _stocked
from tests.sales_stock.test_second_issue_asks import _limit, _within

D = Decimal
CHUTNEY = "Pear Chutney"


def _count_words(count, item: str = CHUTNEY) -> str:
    return (f"Check the unit of {item}: no unit was sent, so this is {count} each. "
            f"{count} {CASE} is {D(count) * FACTOR:f} each.")


def _warnings(card) -> list[str]:
    return [w for w in card["warnings"] if not w.startswith("The same ")]


def _sell(eng, owner, *counts, customer: str = ACME) -> None:
    """Earlier sales of the item, one invoice each, posted."""
    for count in counts:
        _post(eng, owner, "create_invoice", {"customer": customer, "items": [{"item": CHUTNEY, "quantity": str(count)}]})


def _invoice(eng, owner, *lines, customer: str = ACME) -> dict:
    return _card(eng, owner, "create_invoice", {"customer": customer, "items": [
        {"item": CHUTNEY, "quantity": str(q), **more} for q, more in lines]})


def _units_row(card) -> list[str]:
    return [value for label, value in _rows(card) if label == "Units"]


# ---------------------------------------------------------------- the item goes out in cases

def test_a_count_that_is_not_whole_cases_of_an_item_sold_in_cases_warns_and_whole_cases_stay_quiet(books):
    eng, owner = books
    _stocked(eng, owner, sold_in_cases=True)
    card = _invoice(eng, owner, (10, {}))
    assert _warnings(card) == [_count_words(10)]
    assert _units_row(card) == ["Check the unit of line 1: see the warnings."]
    quiet = _invoice(eng, owner, (FACTOR, {}))  # exactly one case
    assert _warnings(quiet) == [] and _units_row(quiet) == []


def test_nine_of_ten_sales_in_whole_cases_make_a_habit_and_eight_do_not(books):
    eng, owner = books
    _stocked(eng, owner)
    _sell(eng, owner, 5, *[FACTOR] * 8)  # eight of nine in whole cases: no habit, and the item was sold before
    assert _warnings(_invoice(eng, owner, (10, {}))) == []
    _sell(eng, owner, FACTOR)  # one loose sale, nine whole cases
    assert _warnings(_invoice(eng, owner, (10, {}))) == [_count_words(10)]


def test_three_sales_in_whole_cases_to_this_customer_make_a_habit_and_two_do_not(books):
    eng, owner = books
    _stocked(eng, owner)
    _sell(eng, owner, 5, 7, 3, 4, customer="Hooli")  # the item is sold loose to another customer
    _sell(eng, owner, 2 * FACTOR, 3 * FACTOR)
    assert _warnings(_invoice(eng, owner, (10, {}))) == []
    _sell(eng, owner, FACTOR)
    assert _warnings(_invoice(eng, owner, (10, {}))) == [_count_words(10)]
    assert _warnings(_invoice(eng, owner, (10, {}), customer="Hooli")) == []


# ---------------------------------------------------------------- a first sale of more than one case

def test_a_first_sale_of_more_than_one_case_not_whole_warns_and_less_than_a_case_stays_quiet(books):
    eng, owner = books
    _stocked(eng, owner)
    assert _warnings(_invoice(eng, owner, (FACTOR + 1, {}))) == [_count_words(FACTOR + 1)]
    assert _warnings(_invoice(eng, owner, (FACTOR - 1, {}))) == []
    assert _warnings(_invoice(eng, owner, (FACTOR, {}))) == []


# ---------------------------------------------------------------- a price that fits a case

def test_a_price_that_fits_a_case_warns_and_exactly_150_percent_stays_quiet(books):
    eng, owner = books
    _stocked(eng, owner)
    price = D("16.65")  # 9 times the list price of one each: nine sixteenths of the list price of a case
    card = _invoice(eng, owner, (2 * FACTOR, {"rate": str(price)}))
    assert _warnings(card) == [
        "The stated rate is below 50% or above 150% of the list price.",
        f"Check the price of {CHUTNEY}: 16.65 is taken for one each. The list price is 1.85 for one each and "
        f"{LIST * FACTOR:.2f} for one {CASE}."]
    edge = LIST * D("1.5")
    assert _warnings(_invoice(eng, owner, (2 * FACTOR, {"rate": str(edge)}))) == []


def test_a_case_price_with_no_unit_is_refused_with_the_price_of_a_case(books):
    eng, owner = books
    _stocked(eng, owner)
    out = _refused(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": CHUTNEY, "quantity": "10", "rate": f"{LIST * FACTOR:.2f}"}]})
    assert out["code"] == "rate_excessive"
    assert out["text"].endswith(f"The list price of one {CASE} is {LIST * FACTOR:.2f}: if the price is for a case, "
                                f"send unit {CASE}.")


def test_a_price_of_one_each_sent_as_the_price_of_a_case_warns(books):
    eng, owner = books
    _stocked(eng, owner)
    card = _invoice(eng, owner, (10, {"unit": CASE, "rate": str(LIST)}))
    assert _warnings(card) == [
        "The stated rate is below 50% or above 150% of the list price.",
        f"Check the price of {CHUTNEY}: 1.85 is taken for one {CASE}. The list price is 1.85 for one each and "
        f"{LIST * FACTOR:.2f} for one {CASE}."]
    assert _warnings(_invoice(eng, owner, (10, {"unit": CASE, "rate": f"{LIST * FACTOR:.2f}"}))) == []


def test_each_sent_gets_no_count_warning(books):
    eng, owner = books
    _stocked(eng, owner, sold_in_cases=True)
    assert _warnings(_invoice(eng, owner, (10, {"unit": "each"}))) == []


# ---------------------------------------------------------------- a credit note

def test_a_credit_that_is_not_whole_cases_of_a_whole_case_line_warns(books):
    eng, owner = books
    _stocked(eng, owner)
    number = _post(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": CHUTNEY, "quantity": str(2 * FACTOR)}]})["data"]["number"]
    card = _card(eng, owner, "create_credit_note", {"invoice": number, "items": [{"item": CHUTNEY, "quantity": "10"}]})
    assert _warnings(card) == [_count_words(10)]
    quiet = _card(eng, owner, "create_credit_note", {"invoice": number, "items": [{"item": CHUTNEY, "quantity": str(FACTOR)}]})
    assert _warnings(quiet) == []


# ---------------------------------------------------------------- every case line, at most five

def test_one_line_in_doubt_names_every_case_line_in_doubt_first_and_at_most_five(books):
    eng, owner = books
    _stocked(eng, owner)
    wholes = [FACTOR * n for n in range(1, 6)]
    card = _invoice(eng, owner, *[(q, {}) for q in wholes[:3]], (FACTOR + 1, {}), *[(q, {}) for q in wholes[3:]])
    assert _units_row(card) == ["Check the unit of line 4: see the warnings."]
    assert _warnings(card) == [_count_words(FACTOR + 1), *[_count_words(q) for q in wholes[:4]],
                               "And 1 more line has no unit."]


# ---------------------------------------------------------------- the owner's posting limit

def test_within_the_limit_the_card_in_doubt_asks_and_the_good_one_posts(books):
    eng, owner = books
    _stocked(eng, owner, sold_in_cases=True)
    _limit(eng, owner)
    out = door.act(eng, "create_invoice", {"customer": ACME, "items": [{"item": CHUTNEY, "quantity": "10"}]}, owner)
    assert out["kind"] == "card"
    _within(eng, owner, "create_invoice", {"customer": ACME, "items": [{"item": CHUTNEY, "quantity": str(2 * FACTOR)}]})
    out = door.act(eng, "create_sales_order", {"customer": ACME, "items": [{"item": CHUTNEY, "quantity": "10"}]}, owner)
    assert out["kind"] == "card"
    _within(eng, owner, "create_sales_order", {"customer": ACME, "items": [{"item": CHUTNEY, "quantity": str(2 * FACTOR)}]})


# ---------------------------------------------------------------- what the warning reads keeps no card waiting

def test_a_card_with_a_warning_still_posts_after_another_sale_of_the_item(books):
    eng, owner = books
    _stocked(eng, owner)
    card = _invoice(eng, owner, (FACTOR + 1, {}))  # a first sale: in doubt
    assert _warnings(card) == [_count_words(FACTOR + 1)]
    # an order of the item is a sale too, and moves no stock: now the item was sold before, and the same count is
    # no longer in doubt
    _post(eng, owner, "create_sales_order", {"customer": "Hooli", "items": [{"item": CHUTNEY, "quantity": "5"}]})
    assert _warnings(_invoice(eng, owner, (FACTOR + 1, {}))) == []
    number = _approve(eng, owner, card)["data"]["number"]
    assert _invoice_line(eng, number)["amount"] == (FACTOR + 1) * LIST


def test_a_card_without_a_warning_does_not_turn_into_an_asking_card_at_the_yes(books):
    eng, owner = books
    _stocked(eng, owner)
    _limit(eng, owner)
    card = _invoice(eng, owner, (FACTOR - 1, {}), (FACTOR * 50, {}))  # above the limit: a card, and no doubt
    assert _warnings(card) == []
    _within(eng, owner, "create_sales_order", {"customer": ACME, "items": [{"item": CHUTNEY,
                                                                            "quantity": str(FACTOR)}]})
    # now the item goes out in whole cases, and the same count would be in doubt
    assert _units_row(_invoice(eng, owner, (FACTOR - 1, {}), (FACTOR * 50, {}))) == [
        "Check the unit of line 1: see the warnings."]
    number = _approve(eng, owner, card)["data"]["number"]
    with eng.connect() as conn:
        lines = conn.execute(select(func.count()).select_from(sales_t.invoice_line).join(
            sales_t.invoice, sales_t.invoice.c.id == sales_t.invoice_line.c.invoice_id).where(
            sales_t.invoice.c.number == number)).scalar_one()
    assert lines == 2


# ---------------------------------------------------------------- the read other apps ask

def test_the_read_service_gives_the_same_words_and_figures(books, monkeypatch):
    eng, owner = books
    _stocked(eng, owner, sold_in_cases=True)
    # an app that sells declares the read, and asks it through the plugin boundary
    quotes = REGISTRY.plugins["sales_quotes"]
    monkeypatch.setattr(quotes, "manifest", quotes.manifest.model_copy(
        update={"uses": [*quotes.manifest.uses, "sales.unit_doubts"]}))
    assert REGISTRY.services["sales.unit_doubts"].effect == "read"
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        ask = {"customer_id": find_customer(ctx, ACME)["id"], "currency": "USD",
               "lines": [{"item_id": find_item(ctx, CHUTNEY)["id"], "quantity": "10"}]}
        got = call_service(ctx, "sales_quotes", "sales.unit_doubts", ask)
        with pytest.raises(Refusal) as bad:  # the input is checked by the read's own model
            call_service(ctx, "sales_quotes", "sales.unit_doubts", {**ask, "lines": [{"quantity": "10"}]})
        assert bad.value.code == "service_input"
    assert got["ask"] is True and got["lines"] == [1]
    assert [s["text"] for s in got["sentences"]] == [_count_words(10)]
    assert [f["value"] for f in got["sentences"][0]["figures"]] == ["10", "10", f"{10 * FACTOR}"]
    assert got["row"] == "Check the unit of line 1: see the warnings."


# ---------------------------------------------------------------- the row that names the lines in doubt

@pytest.mark.parametrize("counts, named, more", [
    ((5,), [1], 0),
    ((1, 2, 3, 4, 5), [1, 2, 3, 4, 5], 0),
    # seven lines in doubt and line 3 one whole case: the first five in doubt have sentences, three more have no unit
    ((1, 2, FACTOR, 4, 5, 6, 7, 8), [1, 2, 4, 5, 6], 3),
])
def test_the_units_row_names_what_the_yes_reads_back_and_nothing_that_no_warning_says(books, counts, named, more):
    from types import SimpleNamespace

    from erpclaw_sales import unit_doubts as ud

    eng, owner = books
    _stocked(eng, owner, sold_in_cases=True)
    card = _invoice(eng, owner, *[(c, {}) for c in counts])
    row = [r for r in card["rows"] if r["label"] == "Units"]
    assert len(row) == 1 and not row[0].get("amounts")  # the row holds no figure of its own
    words = row[0]["value"]
    # the numbers the approval's recheck reads back from the row are the lines in doubt
    shown = SimpleNamespace(extra={"approval_recheck": True,
                                   "shown_lines": [[r["label"], r["value"]] for r in card["rows"]]})
    assert ud._shown_doubts(shown) == named
    which = (f"line {named[0]}" if len(named) == 1
             else "lines " + ", ".join(str(n) for n in named[:-1]) + f" and {named[-1]}")
    assert words == f"Check the {'unit' if len(named) == 1 else 'units'} of {which}: see the warnings."
    # each line the row names has a sentence of its own, and the other lines with no unit are counted after them
    warned = _warnings(card)
    assert [n for n in named if _count_words(counts[n - 1]) in warned] == named
    assert [w for w in warned if w.startswith("And ")] == (
        [f"And {more} more lines have no unit."] if more else [])
    # at the Yes the card is the same card: it posts, with the count as sent
    number = _approve(eng, owner, card)["data"]["number"]
    with eng.connect() as conn:
        posted = conn.execute(select(func.count()).select_from(sales_t.invoice_line).join(
            sales_t.invoice, sales_t.invoice.c.id == sales_t.invoice_line.c.invoice_id).where(
            sales_t.invoice.c.number == number)).scalar_one()
    assert posted == len(counts)


def _fig_paste(eng, owner, **units) -> None:
    """An item whose list price of one each has 4 places, 1.0001, with a unit of 2.5 each: the price of one pack has
    no exact form at 4 places (2.50025)."""
    _post(eng, owner, "add_unit", {"name": "pack 2.5", "category": "each", "factor": "2.5"})
    _post(eng, owner, "add_item", {"name": "Fig Paste", "price": "1.0001", "unit": "each", "kind": "stock",
                                   "valuation_method": "moving_average"})
    _post(eng, owner, "set_item_units", {"item": "Fig Paste", **units})
    _post(eng, owner, "record_opening_stock", {"lines": [
        {"item": "Fig Paste", "warehouse": "Main Warehouse", "quantity": "1000", "rate": "0.40"}]})


def _unit_warnings(card) -> list[str]:
    return [w for w in card["warnings"] if w.startswith(("Check ", "And "))]


def test_a_line_in_doubt_whose_figure_has_no_exact_form_gets_its_own_words_without_it(books):
    eng, owner = books
    _stocked(eng, owner)
    _fig_paste(eng, owner, purchase_unit="pack 2.5")
    # a price with no unit that fits a pack: the list price of a pack is not exact, so it is left out
    card = _card(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Fig Paste", "quantity": "4", "rate": "2.40"}]})
    assert _units_row(card) == ["Check the unit of line 1: see the warnings."]
    assert _unit_warnings(card) == [
        "Check the price of Fig Paste: 2.40 is taken for one each. The list price is 1.0001 for one each, and 2.40 "
        "may be the price of one pack 2.5."]
    # a line said in a unit whose price fits one each: the same, in the words of a line with a unit
    card = _card(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Fig Paste", "quantity": "2", "unit": "pack 2.5", "rate": "1.20"}]})
    assert _units_row(card) == ["Check the unit of line 1: see the warnings."]
    assert _unit_warnings(card) == [
        "Check the price of Fig Paste: 1.20 is taken for one pack 2.5. The list price is 1.0001 for one each, and "
        "1.20 may be the price of one each."]
    assert _approve(eng, owner, card)["kind"] == "posted"


def test_a_count_in_doubt_whose_count_of_packs_has_no_exact_form_gets_its_own_words(books):
    eng, owner = books
    _stocked(eng, owner)
    _fig_paste(eng, owner, sales_unit="pack 2.5")
    card = _card(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Fig Paste", "quantity": "3.0001"}]})
    assert _units_row(card) == ["Check the unit of line 1: see the warnings."]
    assert _unit_warnings(card) == [
        "Check the unit of Fig Paste: no unit was sent, so this is 3.0001 each, not 3.0001 pack 2.5."]


def test_more_than_five_lines_in_doubt_never_count_a_line_said_in_a_unit_as_one_with_no_unit(books):
    eng, owner = books
    _stocked(eng, owner, sold_in_cases=True)
    # six lines with no unit, not whole cases, and a seventh said in cases at the price of one each
    card = _invoice(eng, owner, *[(c, {}) for c in (1, 2, 3, 4, 5, 6)], (2, {"unit": CASE, "rate": str(LIST)}))
    assert _units_row(card) == ["Check the units of lines 1, 2, 3, 4 and 5: see the warnings."]
    assert _unit_warnings(card) == [*[_count_words(c) for c in (1, 2, 3, 4, 5)], "And 1 more line has no unit."]
    assert _approve(eng, owner, card)["kind"] == "posted"

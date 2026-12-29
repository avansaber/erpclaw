"""A counter sale line can name the unit its count and its price are in: the engine works out the count in stock units
and the price of one stock unit once, and the card, the invoice, the ledger and the stock all come from them. A line
with no unit and a count or a price that looks like cases gets the warning of the sales app, and the card asks.

Pear Chutney is kept by the "each" and bought in the "pack 7", in the till's warehouse; each test sets the count, the
unit factor and the price itself and works the expected count and amount out from them. Each card goes through the
door and is approved: the amount the books hold (the invoice line, the ledger and the sale) must be said count x said
price, and the stock that moved said count x factor.
"""
from __future__ import annotations

import json
from decimal import ROUND_HALF_UP, Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import models
from erpclaw_core.common import company_ctx
from erpclaw_core.money import fmt, fmt_rate
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_sales import tables as sales
from tests.card_figures import row_figures, stored
from tests.pos.scenarios import Counter

D = Decimal
FACTOR = 7           # each in one pack
LIST = D("1.30")     # the list price of one each
START = D("3000")    # each on hand in the till's warehouse
CASE = f"pack {FACTOR}"
CHUTNEY = "Pear Chutney"
NO_TAX = {"taxes": []}


def _books(engine, *, sold_in_cases: bool = False) -> Counter:
    c = Counter(engine).start()
    c.play("add_supplier", name="Pottery Works")
    c.play("add_unit", name=CASE, category="each", factor=str(FACTOR))
    c.play("add_item", name=CHUTNEY, price=str(LIST), unit="each", kind="stock", valuation_method="moving_average")
    units = {"item": CHUTNEY, "purchase_unit": CASE}
    if sold_in_cases:
        units["sales_unit"] = CASE
    c.play("set_item_units", **units)
    c.play("record_goods_received", warehouse="Shop Front", supplier="Pottery Works", settlement="still_owed",
           lines=[{"item": CHUTNEY, "quantity": str(START), "rate": "1.00"}])
    return c


def _kept(case_price: Decimal, count: Decimal) -> tuple[Decimal, Decimal]:
    """What the books keep for a count of packs at a price of one pack: the price of one each at 4 places, and the
    amount that count of each comes to at that price."""
    rate = (case_price / FACTOR).quantize(D("0.0001"), ROUND_HALF_UP)
    return rate, (count * FACTOR * rate).quantize(D("0.01"), ROUND_HALF_UP)


def _line(count, **more) -> dict:
    return {"item": CHUTNEY, "quantity": str(count), **NO_TAX, **more}


def _sale(c, *lines, tendered="500.00", **more) -> dict:
    card = c.act("record_counter_sale", till="Front", lines=list(lines), cash_tendered=tendered, **more)
    assert card["kind"] == "card", card
    return card


def _rows(card, label="Item") -> list[str]:
    return [row["value"] for row in card["rows"] if row["label"] == label]


def _warnings(card) -> list[str]:
    return [w for w in card["warnings"] if not w.startswith("The same ")]


def _on_hand(engine) -> Decimal:
    from erpclaw_stock import service

    with engine.connect() as conn:
        ctx = company_ctx(conn)
        item = conn.scalar(select(models.item.c.id).where(models.item.c.name == CHUTNEY))
        warehouse = next(w["id"] for w in service.warehouses(ctx) if w["name"] == "Shop Front")
        return D(service.on_hand(ctx, item, warehouse)[0])


def _invoice_line(engine, number: str) -> dict:
    inv, line = sales.invoice, sales.invoice_line
    with engine.connect() as conn:
        row = conn.execute(select(line.c.quantity, line.c.rate, line.c.amount, inv.c.total).join(
            inv, inv.c.id == line.c.invoice_id).where(inv.c.number == number)).mappings().one()
    return {k: D(v) for k, v in row.items()}


def _sales_credit(posted) -> D:
    """What the sales income account took on the invoice: the credits of its posting that are not tax."""
    return sum((D(leg["amount"]) for posting in posted["ledger"] if posting["voucher_type"] == "sales_invoice"
                for leg in posting["lines"] if leg["side"] == "credit" and leg["account"] == "4100"), D(0))


def _count_words(count) -> str:
    return (f"Check the unit of {CHUTNEY}: no unit was sent, so this is {count} each. "
            f"{count} {CASE} is {D(count) * FACTOR:f} each.")


# ---------------------------------------------------------------- the amount proof

def test_a_sale_in_cases_posts_the_said_count_times_the_said_price(engine):
    c = _books(engine)
    count, case_price = D("3"), D("11.20")
    pieces, amount = count * FACTOR, count * case_price
    card = _sale(c, _line(count, unit="pack", rate=str(case_price)), tendered="70.00")
    piece_price = case_price / FACTOR
    assert _rows(card) == [f"{CHUTNEY} · {pieces:f} each at {fmt_rate(piece_price)} = {fmt(amount)} USD "
                           f"({count:f} {CASE} at {fmt_rate(case_price)})"]
    assert row_figures(engine, card["card_id"], "Item") == [(_rows(card)[0], [
        f"{pieces:f}", f"{piece_price:.2f}", f"{amount:.2f}", f"{count:f}", f"{case_price:.2f}"])]
    posted = c.approve(card)
    sale = posted["data"]
    assert _invoice_line(engine, sale["invoice"]) == {"quantity": pieces, "rate": piece_price, "amount": amount,
                                                      "total": amount}
    assert _sales_credit(posted) == amount == count * case_price
    assert D(sale["total"]) == amount and sale["lines"][0]["quantity"] == f"{pieces:f}"
    assert (sale["lines"][0]["rate"], sale["lines"][0]["amount"]) == (f"{piece_price:.2f}", f"{amount:.2f}")
    assert _on_hand(engine) == START - pieces


def test_a_sale_in_cases_with_no_price_takes_the_list_price_of_one_each(engine):
    c = _books(engine)
    count = D("3")
    pieces, amount = count * FACTOR, count * FACTOR * LIST
    card = _sale(c, _line(count, unit=CASE), tendered="100.00")
    assert _rows(card) == [f"{CHUTNEY} · {pieces:f} each at {fmt_rate(LIST)} = {fmt(amount)} USD "
                           f"({count:f} {CASE} at {fmt_rate(LIST * FACTOR)})"]
    assert row_figures(engine, card["card_id"], "Item")[0][1] == [
        f"{pieces:f}", f"{LIST:.2f}", f"{amount:.2f}", f"{count:f}", f"{LIST * FACTOR:.2f}"]
    posted = c.approve(card)
    assert _invoice_line(engine, posted["data"]["invoice"])["amount"] == amount
    assert _sales_credit(posted) == amount
    assert _on_hand(engine) == START - pieces


def test_a_case_price_that_needs_more_places_is_exact_or_refused_with_both_amounts(engine):
    c = _books(engine)
    # 3 packs at 9.99 come to 29.97; one each at 4 places is 1.4271, and 21 x 1.4271 gives 29.97 too: kept
    count, case_price = D("3"), D("9.99")
    rate, books_amount = _kept(case_price, count)
    assert books_amount == count * case_price
    card = _sale(c, _line(count, unit=CASE, rate=str(case_price)), tendered="100.00")
    assert _rows(card)[0].startswith(f"{CHUTNEY} · 21 each at {fmt_rate(rate)} = {fmt(books_amount)} USD "
                                     f"(3 {CASE} at 9.99)")
    assert _invoice_line(engine, c.approve(card)["data"]["invoice"])["amount"] == count * case_price
    # 40 packs at 9.99 come to 399.60, and 280 x 1.4271 gives 399.59: refused, never posted some cents wrong
    count = D("40")
    rate, books_amount = _kept(case_price, count)
    assert books_amount != count * case_price
    out = c.act("record_counter_sale", till="Front", lines=[_line(count, unit=CASE, rate=str(case_price))],
                cash_tendered="500.00")
    assert out["kind"] == "refusal" and out["code"] == "unit_price_not_exact" and out["field"] == "lines.0.rate"
    assert out["text"] == (f"40 {CASE} at 9.99 come to {fmt(count * case_price)}. The books keep the price of one "
                           f"each with 4 places, {fmt_rate(rate)}, and that gives {fmt(books_amount)}. "
                           "Give the price of one each.")


def test_an_unknown_unit_or_one_of_another_kind_asks_on_the_field_of_its_line(engine):
    c = _books(engine)
    c.play("add_unit", name="kg", category="weight", factor="1")
    out = c.act("record_counter_sale", till="Front", lines=[_line(1), _line(2, unit="pallet")], cash_tendered="50.00")
    assert out["code"] == "unit_unknown" and out["field"] == "lines.1.unit"
    out = c.act("record_counter_sale", till="Front", lines=[_line(2, unit="kg")], cash_tendered="50.00")
    assert out["code"] == "unit_wrong_category" and out["field"] == "lines.0.unit"


def test_a_count_with_no_exact_stock_count_is_refused(engine):
    c = _books(engine)
    c.play("add_unit", name="piece", category="count", factor="1")
    c.play("add_unit", name="trio", category="count", factor="3")
    c.play("add_item", name="Quail Egg", price="3.00", unit="trio", kind="stock", valuation_method="moving_average")
    out = c.act("record_counter_sale", till="Front", lines=[{"item": "Quail Egg", "quantity": "1", "unit": "piece"}],
                cash_tendered="50.00")
    assert out["code"] == "unit_not_exact" and out["field"] == "lines.0.quantity"
    assert out["text"] == "1 piece of Quail Egg is not an exact number of trio. Give the quantity in trio."


def test_a_sale_in_cases_returned_in_full_puts_the_stock_back_and_the_next_sale_is_exact(engine):
    c = _books(engine)
    count, case_price = D("2"), D("10.50")
    posted = c.approve(_sale(c, _line(count, unit=CASE, rate=str(case_price)), tendered="70.00"))
    sale = posted["data"]
    assert _on_hand(engine) == START - count * FACTOR
    back = c.act("return_counter_sale", sale=sale["number"], everything=True, tender="cash")
    credit = c.approve(back)["data"]
    assert D(credit["refund"]) == count * case_price
    assert _on_hand(engine) == START
    again = c.approve(_sale(c, _line(1, unit=CASE, rate="9.80"), tendered="30.00"))
    assert _invoice_line(engine, again["data"]["invoice"])["amount"] == D("9.80")
    assert _on_hand(engine) == START - FACTOR


# ---------------------------------------------------------------- a line with no unit, and the stock unit

def test_a_line_with_no_unit_or_the_stock_unit_has_the_row_it_always_had(engine):
    c = _books(engine)
    plain = _sale(c, _line(5), tendered="20.00")
    each = _sale(c, _line(5, unit="each"), tendered="20.00")
    row = f"{CHUTNEY} · 5 each at {fmt_rate(LIST)} = {fmt(5 * LIST)} USD"
    assert _rows(plain) == _rows(each) == [row]
    assert row_figures(engine, plain["card_id"], "Item") == row_figures(engine, each["card_id"], "Item")
    assert _warnings(plain) == _warnings(each) == [] and "Units" not in [r["label"] for r in plain["rows"]]
    assert stored(engine, plain["card_id"]).get("policy_class") is None
    posted = c.approve(each)
    assert _invoice_line(engine, posted["data"]["invoice"])["amount"] == 5 * LIST
    assert _on_hand(engine) == START - 5


# ---------------------------------------------------------------- the warning

def test_a_line_with_no_unit_and_a_count_of_cases_warns_and_the_card_asks(engine):
    c = _books(engine, sold_in_cases=True)
    card = _sale(c, _line(10), tendered="30.00")
    assert _warnings(card) == [_count_words(10)]
    assert _rows(card, "Units") == ["Check the unit of line 1: see the warnings."]
    assert stored(engine, card["card_id"])["policy_class"] == "ask"
    # the figures of the row and then of the warning, in the order of their words
    assert row_figures(engine, card["card_id"], "Item")[0][1] == ["10", f"{LIST:.2f}", f"{10 * LIST:.2f}"]
    stored_card = stored(engine, card["card_id"])
    assert [a["value"] for a in stored_card["amounts"] if a["where"] == "warnings"] == ["10", "10", f"{10 * FACTOR}"]
    quiet = _sale(c, _line(FACTOR), tendered="40.00")  # exactly one case
    assert _warnings(quiet) == [] and _rows(quiet, "Units") == []
    assert stored(engine, quiet["card_id"]).get("policy_class") is None
    # the card in doubt posts only on the Yes, with the count as sent
    posted = c.approve(card)
    assert _invoice_line(engine, posted["data"]["invoice"])["amount"] == 10 * LIST


def test_within_the_limit_the_card_in_doubt_asks_and_the_good_one_posts(engine):
    c = _books(engine, sold_in_cases=True)
    c.play("set_policy_limit", amount="500.00")
    out = c.act("record_counter_sale", till="Front", lines=[_line(FACTOR)], cash_tendered="40.00")
    assert out["kind"] == "posted", out  # one whole case is within the limit
    out = c.act("record_counter_sale", till="Front", lines=[_line(10)], cash_tendered="40.00")
    assert out["kind"] == "card" and _warnings(out) == [_count_words(10)]


def test_a_price_that_fits_a_case_warns_and_exactly_150_percent_stays_quiet(engine):
    c = _books(engine)
    case = LIST * FACTOR
    card = _sale(c, _line(3 * FACTOR, rate="5.00"), tendered="600.00")  # 5.00 for one each: a price of a pack
    assert _warnings(card) == [f"Check the price of {CHUTNEY}: 5.00 is taken for one each. The list price is "
                               f"{fmt_rate(LIST)} for one each and {case:.2f} for one {CASE}."]
    assert _rows(card, "Units") == ["Check the unit of line 1: see the warnings."]
    sent = _sale(c, _line(10, unit=CASE, rate=str(LIST)), tendered="50.00")
    assert _warnings(sent) == [f"Check the price of {CHUTNEY}: {fmt_rate(LIST)} is taken for one {CASE}. The list "
                               f"price is {fmt_rate(LIST)} for one each and {case:.2f} for one {CASE}."]
    assert _warnings(_sale(c, _line(10, unit=CASE, rate=f"{case:.2f}"), tendered="400.00")) == []
    assert _warnings(_sale(c, _line(3 * FACTOR, rate=f"{LIST * D('1.5'):.2f}"), tendered="100.00")) == []


def test_what_the_warning_reads_keeps_no_card_waiting(engine):
    c = _books(engine)
    card = _sale(c, _line(FACTOR + 1), tendered="40.00")  # a first sale of the item, more than one case: in doubt
    assert _warnings(card) == [_count_words(FACTOR + 1)]
    # an order of the item is a sale too: now the item was sold before, and the same count is no longer in doubt
    c.play("create_sales_order", customer="Hooli", items=[{"item": CHUTNEY, "quantity": "5"}])
    assert _warnings(_sale(c, _line(FACTOR + 1), tendered="40.00")) == []
    posted = c.approve(card)  # the Yes still works, with the same amount
    assert _invoice_line(engine, posted["data"]["invoice"])["amount"] == (FACTOR + 1) * LIST


def test_a_card_without_a_warning_does_not_turn_into_an_asking_card_at_the_yes(engine):
    c = _books(engine)
    card = _sale(c, _line(FACTOR - 1), tendered="40.00")  # no doubt
    assert _warnings(card) == [] and stored(engine, card["card_id"]).get("policy_class") is None
    c.play("create_sales_order", customer="Hooli", items=[{"item": CHUTNEY, "quantity": str(FACTOR)}])
    # now the item goes out in whole cases, and the same count would be in doubt
    assert _rows(_sale(c, _line(FACTOR - 1), tendered="40.00"), "Units") == [
        "Check the unit of line 1: see the warnings."]
    posted = c.approve(card)
    assert _invoice_line(engine, posted["data"]["invoice"])["amount"] == (FACTOR - 1) * LIST


# ---------------------------------------------------------------- the words of the fields

UNIT = ("The unit that the quantity and the price are in, as the owner said it, e.g. case. Leave it out only when "
        "the owner named no unit.")
QUANTITY = "How many, exactly as the owner said, in the unit of the line."
RATE = ("Only when the owner said a price: that price for one of the line's unit, as decimal text, e.g. 120.00. Else "
        "leave it out; the customer's price list or the item's own price is used.")


def test_the_till_offers_the_unit_of_a_line_with_its_words():
    load_plugins()
    contract = REGISTRY.contracts["record_counter_sale"]
    schema = contract.tool_schema()["function"]
    line = schema["parameters"]["properties"]["lines"]["items"]
    assert line["properties"]["unit"]["description"] == UNIT
    assert "unit" not in line.get("required", [])
    assert line["properties"]["quantity"]["description"] == QUANTITY
    assert line["properties"]["rate"]["description"] == RATE
    assert "convert" not in json.dumps(schema).lower()
    # a call with no unit stores what it stored before; a call with one keeps the unit for the recheck
    call = {"till": "Front", "lines": [{"item": "Gift Wrap", "quantity": "2"}]}
    kept = contract.input_model.model_validate(call).model_dump(mode="json")
    assert kept["lines"] == [{"item": "Gift Wrap", "scanned_code": None, "quantity": "2", "rate": None,
                              "taxes": None}]
    said = {**call, "lines": [{**call["lines"][0], "unit": "case"}]}
    assert contract.input_model.model_validate(said).model_dump(mode="json")["lines"][0]["unit"] == "case"

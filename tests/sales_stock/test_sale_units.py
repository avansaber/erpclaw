"""A sale line can name the unit its count and its price are in: the engine works out the count in stock units and the
price of one stock unit, once, and every amount comes from them.

Stark Manufacturing in USD (the books of test_bill_delivered_order). Pear Chutney is kept by the "each" and bought in
the "case 16"; each test sets the count, the unit factor and the price itself and works the expected count and amount
out from them. Each card goes through the door, so the order of its amounts is checked, and each is approved: the
amount the books hold (the ledger and the stored document) must be said count x said price, and the stock that moved
said count x factor.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.money import fmt, fmt_rate
from erpclaw_sales import service
from erpclaw_sales import tables as sales_t

from tests.sales_stock.test_bill_delivered_order import (ACME, _approve, _card, _cost_of_goods_sold, _on_hand, _post,
                                                         _refused, _rows, books)  # noqa: F401 (the books fixture)

D = Decimal
FACTOR = 16          # each in one case
LIST = D("1.85")     # the list price of one each
START = D("5000")    # each on hand
CASE = f"case {FACTOR}"


def _stocked(eng, owner, *, sold_in_cases: bool = False) -> None:
    _post(eng, owner, "add_unit", {"name": CASE, "category": "each", "factor": str(FACTOR)})
    _post(eng, owner, "add_unit", {"name": "dozen box", "category": "each", "factor": "12"})
    _post(eng, owner, "add_unit", {"name": "kg", "category": "weight", "factor": "1"})
    _post(eng, owner, "add_item", {"name": "Pear Chutney", "price": str(LIST), "unit": "each", "kind": "stock",
                                   "valuation_method": "moving_average"})
    units = {"item": "Pear Chutney", "purchase_unit": CASE}
    if sold_in_cases:
        units["sales_unit"] = CASE
    _post(eng, owner, "set_item_units", units)
    _post(eng, owner, "record_opening_stock", {"lines": [
        {"item": "Pear Chutney", "warehouse": "Main Warehouse", "quantity": str(START), "rate": "1.00"}]})


def _items(card, label: str = "Item") -> list[str]:
    return [value for lb, value in _rows(card) if lb == label]


def _figures(card, label: str = "Item") -> list[list[str]]:
    return [row["amounts"] for row in card["rows"] if row["label"] == label]


def _account_moves(eng, number: str) -> tuple[Decimal, Decimal]:
    """The receivable debit less credit, and the sales income credit less debit less what the sales returns account
    took back, of all postings."""
    entry, account = m.ledger_entry, m.account
    out = []
    with eng.connect() as conn:
        for where, sign in ((account.c.number == service.AR, 1),
                            ((account.c.number == service.SALES) | (account.c.account_type == "sales_returns"), -1)):
            rows = conn.execute(select(entry.c.debit, entry.c.credit).join(
                account, account.c.id == entry.c.account_id).where(where)).all()
            out.append(sign * sum((D(r.debit) - D(r.credit) for r in rows), D(0)))
    return out[0], out[1]


def _invoice_line(eng, number: str) -> dict:
    inv, line = sales_t.invoice, sales_t.invoice_line
    with eng.connect() as conn:
        row = conn.execute(select(line.c.quantity, line.c.rate, line.c.amount, inv.c.total).join(
            inv, inv.c.id == line.c.invoice_id).where(inv.c.number == number)).mappings().one()
    return {k: D(v) for k, v in row.items()}


# ---------------------------------------------------------------- create_invoice

def test_an_invoice_in_cases_posts_the_said_count_times_the_said_price(books):
    eng, owner = books
    _stocked(eng, owner)
    count, case_price = D("7"), LIST * FACTOR
    pieces, amount = count * FACTOR, count * case_price
    card = _card(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Pear Chutney", "quantity": str(count), "unit": "case", "rate": str(case_price)}]})
    piece_price = case_price / FACTOR
    assert _items(card) == [f"{pieces:f} x Pear Chutney @ {fmt_rate(piece_price)} = {fmt(amount)} "
                            f"({count:f} {CASE} at {fmt_rate(case_price)})"]
    assert _figures(card) == [[f"{piece_price:.2f}", f"{amount:.2f}", f"{count:f}", f"{case_price:.2f}"]]
    assert ["List price", f"{fmt_rate(LIST)} each; difference 0.00"] in _rows(card)
    number = _approve(eng, owner, card)["data"]["number"]
    assert _invoice_line(eng, number) == {"quantity": pieces, "rate": piece_price, "amount": amount, "total": amount}
    assert _account_moves(eng, number) == (amount, amount)
    assert _on_hand(eng, "Pear Chutney")[0] == START - pieces


def test_an_invoice_in_cases_with_no_price_takes_the_list_price_of_one_each(books):
    eng, owner = books
    _stocked(eng, owner)
    count = D("3")
    pieces, amount = count * FACTOR, count * FACTOR * LIST
    card = _card(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Pear Chutney", "quantity": str(count), "unit": CASE}]})
    assert _items(card) == [f"{pieces:f} x Pear Chutney @ {fmt_rate(LIST)} = {fmt(amount)} "
                            f"({count:f} {CASE} at {fmt_rate(LIST * FACTOR)})"]
    filled = [f for f in card["filled_in"] if f["field"] == "items.0.rate"]
    assert filled and filled[0]["value"] == f"{LIST * FACTOR:.2f}"
    number = _approve(eng, owner, card)["data"]["number"]
    assert _invoice_line(eng, number)["amount"] == amount
    assert _account_moves(eng, number) == (amount, amount)
    assert _on_hand(eng, "Pear Chutney")[0] == START - pieces


def test_a_case_price_that_needs_more_places_is_exact_or_refused_with_both_amounts(books):
    eng, owner = books
    _stocked(eng, owner)
    # 10 cases at 10.01 come to 100.10; one each at 4 places is 0.6256, and 160 x 0.6256 = 100.096 is 100.10
    card = _card(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Pear Chutney", "quantity": "10", "unit": CASE, "rate": "10.01"}]})
    assert _items(card)[0].startswith("160 x Pear Chutney @ 0.6256 = 100.10 (10 case 16 at 10.01)")
    number = _approve(eng, owner, card)["data"]["number"]
    assert _invoice_line(eng, number)["amount"] == D("100.10")
    # 100 cases at 10.01 come to 1,001.00; 1,600 x 0.6256 = 1,000.96: refused, never posted some cents wrong
    out = _refused(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Pear Chutney", "quantity": "100", "unit": CASE, "rate": "10.01"}]})
    assert out["code"] == "unit_price_not_exact"
    assert out["field"] == "items.0.rate"
    assert out["text"] == ("100 case 16 at 10.01 come to 1,001.00. The books keep the price of one each with 4 "
                           "places, 0.6256, and that gives 1,000.96. Give the price of one each.")


def test_an_unknown_unit_or_one_of_another_kind_asks_on_the_field_of_its_line(books):
    eng, owner = books
    _stocked(eng, owner)
    out = _refused(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Pear Chutney", "quantity": "1"},
        {"item": "Pear Chutney", "quantity": "2", "unit": "pallet"}]})
    assert out["code"] == "unit_unknown"
    assert out["field"] == "items.1.unit"
    out = _refused(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Pear Chutney", "quantity": "2", "unit": "kg"}]})
    assert out["code"] == "unit_wrong_category"
    assert out["field"] == "items.0.unit"


def test_each_sent_changes_nothing_and_another_units_bracket_comes_first(books):
    eng, owner = books
    _stocked(eng, owner)
    card = _card(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Pear Chutney", "quantity": "10", "unit": "each"},
        {"item": "Pear Chutney", "quantity": "4", "unit": "dozen box", "rate": "30.00"}]})
    assert _items(card) == ["10 x Pear Chutney @ 1.85 = 18.50 (less than one case 16)",
                            "48 x Pear Chutney @ 2.50 = 120.00 (4 dozen box at 30.00) (3 case 16)"]
    assert _figures(card) == [["1.85", "18.50"], ["2.50", "120.00", "4", "30.00", "3"]]


def test_a_count_with_no_exact_stock_count_is_refused(books):
    eng, owner = books
    _post(eng, owner, "add_unit", {"name": "piece", "category": "count", "factor": "1"})
    _post(eng, owner, "add_unit", {"name": "dozen", "category": "count", "factor": "12"})
    _post(eng, owner, "add_item", {"name": "Hen Egg", "price": "3.00", "unit": "dozen", "kind": "stock",
                                   "valuation_method": "moving_average"})
    _post(eng, owner, "record_opening_stock", {"lines": [
        {"item": "Hen Egg", "warehouse": "Main Warehouse", "quantity": "100", "rate": "1.00"}]})
    out = _refused(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Hen Egg", "quantity": "1", "unit": "piece"}]})
    assert out["code"] == "unit_not_exact"
    assert out["text"] == "1 piece of Hen Egg is not an exact number of dozen. Give the quantity in dozen."
    # 6 pieces are exactly half a dozen
    card = _card(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Hen Egg", "quantity": "6", "unit": "piece", "rate": "0.25"}]})
    assert _items(card) == ["0.5 x Hen Egg @ 3.00 = 1.50 (6 piece at 0.25)"]


def test_a_foreign_invoice_in_cases_says_the_price_in_its_own_currency(books):
    eng, owner = books
    _stocked(eng, owner)
    _post(eng, owner, "set_exchange_rate", {"currency": "EUR", "rate": "1.10"})
    count, case_price = D("2"), D("30.00")
    amount = count * case_price
    card = _card(eng, owner, "create_invoice", {"customer": ACME, "currency": "EUR", "items": [
        {"item": "Pear Chutney", "quantity": str(count), "unit": CASE, "rate": str(case_price)}]})
    assert _items(card) == [f"32 x Pear Chutney @ 1.875 = {fmt(amount, 'EUR')} EUR = 66.00 USD "
                            f"(2 {CASE} at 30.00)"]
    number = _approve(eng, owner, card)["data"]["number"]
    assert _invoice_line(eng, number)["amount"] == amount


def test_a_discount_on_an_invoice_in_cases_comes_off_the_said_amount(books):
    eng, owner = books
    _stocked(eng, owner)
    count, case_price = D("4"), D("32.00")
    amount = count * case_price
    card = _card(eng, owner, "create_invoice", {"customer": ACME, "discount_percent": "10", "items": [
        {"item": "Pear Chutney", "quantity": str(count), "unit": CASE, "rate": str(case_price)}]})
    number = _approve(eng, owner, card)["data"]["number"]
    assert _invoice_line(eng, number)["amount"] == amount
    assert _invoice_line(eng, number)["total"] == amount - amount / 10
    assert _on_hand(eng, "Pear Chutney")[0] == START - count * FACTOR


def test_an_old_call_with_no_unit_keeps_its_card_and_its_stored_input(books):
    eng, owner = books
    _stocked(eng, owner)
    card = _card(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Pear Chutney", "quantity": "32", "rate": "1.85"}]})
    assert _items(card) == ["32 x Pear Chutney @ 1.85 = 59.20 (2 case 16)"]
    assert "unit" not in card["fields"]["items"][0]


def _order_lines(eng, number: str) -> list[dict]:
    order, line = sales_t.order, sales_t.order_line
    with eng.connect() as conn:
        head = conn.execute(select(order).where(order.c.number == number)).mappings().one()
        rows = conn.execute(select(line.c.quantity, line.c.rate, line.c.amount).where(
            line.c.order_id == head["id"], line.c.revision == head["revision"]).order_by(line.c.line_no)).mappings()
        return [{**{k: D(v) for k, v in r.items()}, "total": D(head["total"])} for r in rows]


def _credit_total(eng, number: str) -> Decimal:
    with eng.connect() as conn:
        return D(conn.execute(select(sales_t.credit_note.c.total).where(
            sales_t.credit_note.c.number == number)).scalar_one())


# ---------------------------------------------------------------- the order, its change, its delivery and return

def test_an_order_in_cases_holds_the_said_count_times_the_said_price(books):
    eng, owner = books
    _stocked(eng, owner)
    count, case_price = D("5"), D("32.00")
    card = _card(eng, owner, "create_sales_order", {"customer": ACME, "items": [
        {"item": "Pear Chutney", "quantity": str(count), "unit": "cases", "rate": str(case_price)}]})
    assert _items(card) == [f"{count * FACTOR:f} x Pear Chutney @ 2.00 = {fmt(count * case_price)} "
                            f"({count:f} {CASE} at {fmt_rate(case_price)})"]
    number = _approve(eng, owner, card)["data"]["number"]
    assert _order_lines(eng, number) == [{"quantity": count * FACTOR, "rate": case_price / FACTOR,
                                          "amount": count * case_price, "total": count * case_price}]


def test_a_change_of_an_order_in_cases_counts_the_cases_at_the_kept_price(books):
    eng, owner = books
    _stocked(eng, owner)
    number = _post(eng, owner, "create_sales_order", {"customer": ACME, "items": [
        {"item": "Pear Chutney", "quantity": "20"}]})["data"]["number"]
    count = D("7")
    card = _card(eng, owner, "change_sales_order", {"order": number, "items": [
        {"item": "Pear Chutney", "quantity": str(count), "unit": CASE}]})
    case_price = LIST * FACTOR  # the kept price of one each, for a case
    assert _items(card) == [f"{count * FACTOR:f} x Pear Chutney @ {fmt_rate(LIST)} = {fmt(count * case_price)} "
                            f"({count:f} {CASE} at {fmt_rate(case_price)})"]
    _approve(eng, owner, card)
    assert _order_lines(eng, number) == [{"quantity": count * FACTOR, "rate": LIST,
                                          "amount": count * case_price, "total": count * case_price}]


def test_a_delivery_and_a_return_in_cases_move_the_count_times_the_factor_and_the_bill_follows(books):
    eng, owner = books
    _stocked(eng, owner)
    ordered, sent, back = D("5"), D("2"), D("1")
    number = _post(eng, owner, "create_sales_order", {"customer": ACME, "items": [
        {"item": "Pear Chutney", "quantity": str(ordered), "unit": CASE}]})["data"]["number"]
    card = _card(eng, owner, "deliver_order", {"order": number, "items": [
        {"item": "Pear Chutney", "quantity": str(sent), "unit": CASE}]})
    assert _items(card, "Deliver") == [f"{sent * FACTOR:f} x Pear Chutney (of {ordered * FACTOR:f} ordered) "
                                       f"({sent:f} {CASE})"]
    delivery = _approve(eng, owner, card)["data"]["number"]
    assert _on_hand(eng, "Pear Chutney")[0] == START - sent * FACTOR
    card = _card(eng, owner, "record_sales_return", {"delivery": delivery, "items": [
        {"item": "Pear Chutney", "quantity": str(back), "unit": "case"}]})
    assert _items(card, "Return")[0].endswith(f"({back:f} {CASE})")
    _approve(eng, owner, card)
    assert _on_hand(eng, "Pear Chutney")[0] == START - (sent - back) * FACTOR
    # the bill of the order takes what is delivered and not returned, at the order's price of one each
    billed = _post(eng, owner, "create_invoice", {"customer": ACME, "order": number})["data"]["number"]
    amount = (sent - back) * LIST * FACTOR
    assert _invoice_line(eng, billed) == {"quantity": (sent - back) * FACTOR, "rate": LIST, "amount": amount,
                                          "total": amount}
    assert _account_moves(eng, billed) == (amount, amount)


# ---------------------------------------------------------------- the credit note, and undo then act again

def _books_state(eng) -> tuple:
    """The stock count and value of the item, the receivable, the sales income and the cost of goods sold."""
    return (*_on_hand(eng, "Pear Chutney"), *_account_moves(eng, ""), _cost_of_goods_sold(eng))


def test_undo_in_cases_then_sell_again(books):
    eng, owner = books
    _stocked(eng, owner)
    count, case_price, part = D("9"), D("32.00"), D("4")
    start = _books_state(eng)
    number = _post(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Pear Chutney", "quantity": str(count), "unit": CASE, "rate": str(case_price)}]})["data"]["number"]
    sold = _books_state(eng)
    cost = sold[4] - start[4]
    assert sold[0] == START - count * FACTOR and cost > 0
    assert sold[1] == start[1] - cost  # the stock value went out as the cost of the sale
    card = _card(eng, owner, "create_credit_note", {"invoice": number, "items": [
        {"item": "Pear Chutney", "quantity": str(part), "unit": CASE}]})
    assert _items(card, "Credit") == [f"line 1: {part * FACTOR:f} x Pear Chutney @ 2.00 = {fmt(part * case_price)} "
                                      f"({part:f} {CASE} at {fmt_rate(case_price)})"]
    first = _approve(eng, owner, card)["data"]["number"]
    assert _credit_total(eng, first) == part * case_price
    credited = _books_state(eng)
    assert credited[0] == START - (count - part) * FACTOR
    assert credited[2:4] == ((count - part) * case_price, (count - part) * case_price)
    rest = count - part
    second = _post(eng, owner, "create_credit_note", {"invoice": number, "items": [
        {"item": "Pear Chutney", "quantity": str(rest), "unit": "case"}]})["data"]["number"]
    assert _credit_total(eng, second) == rest * case_price
    assert _books_state(eng) == start  # all back: the count, the value, the receivable, the income and the cost
    with eng.connect() as conn:
        assert D(conn.execute(select(sales_t.invoice.c.outstanding).where(
            sales_t.invoice.c.number == number)).scalar_one()) == 0
    # undo the credits, each back to where the books stood before it, then cancel the invoice
    _post(eng, owner, "reverse_credit_note", {"credit_note": second})
    assert _books_state(eng) == credited
    _post(eng, owner, "reverse_credit_note", {"credit_note": first})
    assert _books_state(eng) == sold
    _post(eng, owner, "cancel_invoice", {"invoice": number})
    assert _books_state(eng) == start
    # and a new sale in cases after the undo moves the same stock at the same cost
    again = _post(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Pear Chutney", "quantity": str(count), "unit": CASE, "rate": str(case_price)}]})["data"]["number"]
    assert _invoice_line(eng, again)["amount"] == count * case_price
    assert _books_state(eng) == sold


def test_a_credit_in_more_cases_than_were_sold_is_refused(books):
    eng, owner = books
    _stocked(eng, owner)
    number = _post(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Pear Chutney", "quantity": "2", "unit": CASE}]})["data"]["number"]
    out = _refused(eng, owner, "create_credit_note", {"invoice": number, "items": [
        {"item": "Pear Chutney", "quantity": "3", "unit": CASE}]})
    assert out["code"] == "over_credit"


# ---------------------------------------------------------------- a price list rate for a case

def _list_rate(eng, list_name: str) -> Decimal:
    with eng.connect() as conn:
        return D(conn.execute(select(sales_t.item_price.c.rate).join(
            sales_t.price_list, sales_t.price_list.c.id == sales_t.item_price.c.price_list_id).where(
            sales_t.price_list.c.name == list_name)).scalar_one())


def test_a_list_price_for_a_case_is_kept_as_the_price_of_one_each(books):
    eng, owner = books
    _stocked(eng, owner)
    case_price = D("32.00")  # 2.00 for one each: the result keeps the places of a price, not 2
    card = _card(eng, owner, "set_item_price", {"price_list": "Wholesale", "item": "Pear Chutney",
                                                "rate": str(case_price), "unit": CASE})
    piece = case_price / FACTOR
    assert ["Rate", f"{fmt_rate(piece)} USD per each ({fmt_rate(case_price)} per {CASE})"] in _rows(card)
    assert _figures(card, "Rate") == [[f"{piece:.2f}", f"{case_price:.2f}"]]
    out = _approve(eng, owner, card)
    assert _list_rate(eng, "Wholesale") * FACTOR == case_price
    # the result writes the price of one each as the card does, with the places of a price
    assert out["data"]["rate"] == f"{piece:.2f}"
    assert out["text"] == (f"Set the Wholesale rate of Pear Chutney to {piece:.2f} USD per each "
                           f"({case_price:.2f} per {CASE}).")
    # a customer on the list buys a case at that price, and the books hold count x price
    _post(eng, owner, "set_customer_price_list", {"customer": ACME, "price_list": "Wholesale"})
    count = D("3")
    number = _post(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Pear Chutney", "quantity": str(count), "unit": CASE}]})["data"]["number"]
    assert _invoice_line(eng, number)["amount"] == count * case_price
    assert _on_hand(eng, "Pear Chutney")[0] == START - count * FACTOR


def test_a_list_price_for_a_case_with_no_exact_price_of_one_each_is_refused(books):
    eng, owner = books
    _stocked(eng, owner)
    out = _refused(eng, owner, "set_item_price", {"price_list": "Wholesale", "item": "Pear Chutney",
                                                 "rate": "49.99", "unit": CASE})
    assert out["code"] == "unit_price_not_exact"
    assert out["text"] == ("49.99 for one case 16 is not an exact price of one each with 4 places. "
                           "Give the price of one each.")


# ---------------------------------------------------------------- the repeating invoice keeps stock units

def _schedule_lines(eng, number: str) -> list[dict]:
    from erpclaw_sales.recurring import recurring, recurring_line

    with eng.connect() as conn:
        rid = conn.execute(select(recurring.c.id).where(recurring.c.number == number)).scalar_one()
        return [{k: D(v) for k, v in r.items()} for r in conn.execute(select(
            recurring_line.c.quantity, recurring_line.c.rate, recurring_line.c.amount).where(
            recurring_line.c.recurring_id == rid).order_by(recurring_line.c.position)).mappings()]


def test_a_repeating_invoice_in_cases_keeps_stock_units_and_each_run_posts_count_times_price(books):
    eng, owner = books
    _stocked(eng, owner)
    count, case_price = D("5"), D("32.00")
    card = _card(eng, owner, "create_recurring_invoice", {"customer": ACME, "unit": "month", "items": [
        {"item": "Pear Chutney", "quantity": str(count), "unit": CASE, "rate": str(case_price)}]})
    assert _items(card) == [f"{count * FACTOR:f} x Pear Chutney @ 2.00 = {fmt(count * case_price)} "
                            f"({count:f} {CASE} at {fmt_rate(case_price)})"]
    number = _approve(eng, owner, card)["data"]["number"]
    assert _schedule_lines(eng, number) == [{"quantity": count * FACTOR, "rate": case_price / FACTOR,
                                             "amount": count * case_price}]
    made = _approve(eng, owner, _card(eng, owner, "make_due_invoices", {}))
    with eng.connect() as conn:
        invoice = conn.execute(select(sales_t.invoice.c.number).order_by(
            sales_t.invoice.c.number.desc())).scalars().first()
    assert made["kind"] == "posted"
    assert _invoice_line(eng, invoice)["amount"] == count * case_price
    assert _account_moves(eng, invoice) == (count * case_price, count * case_price)
    assert _on_hand(eng, "Pear Chutney")[0] == START - count * FACTOR
    # a change in cases with no price takes the list price of one each, and the schedule keeps stock units
    fewer = D("3")
    card = _card(eng, owner, "change_recurring_invoice", {"recurring": number, "items": [
        {"item": "Pear Chutney", "quantity": str(fewer), "unit": "case"}]})
    assert _items(card) == [f"{fewer * FACTOR:f} x Pear Chutney @ {fmt_rate(LIST)} = {fmt(fewer * FACTOR * LIST)} "
                            f"({fewer:f} {CASE} at {fmt_rate(FACTOR * LIST)})"]
    _approve(eng, owner, card)
    assert _schedule_lines(eng, number) == [{"quantity": fewer * FACTOR, "rate": LIST,
                                             "amount": fewer * FACTOR * LIST}]


def test_a_repeating_invoice_warns_when_it_is_made_and_never_in_its_run(books):
    eng, owner = books
    _stocked(eng, owner, sold_in_cases=True)
    count = D("13")  # no unit, and not whole cases of an item sold in cases
    card = _card(eng, owner, "create_recurring_invoice", {"customer": ACME, "unit": "month", "items": [
        {"item": "Pear Chutney", "quantity": str(count)}]})
    assert [w for w in card["warnings"] if w.startswith("Check the unit")] == [
        f"Check the unit of Pear Chutney: no unit was sent, so this is {count} each. "
        f"{count} {CASE} is {count * FACTOR:f} each."]
    assert _items(card, "Units") == ["Check the unit of line 1: see the warnings."]
    _approve(eng, owner, card)
    run = _card(eng, owner, "make_due_invoices", {})
    assert not [w for w in run["warnings"] if w.startswith("Check the") or "no unit" in w]
    assert _items(run, "Units") == []
    assert _approve(eng, owner, run)["kind"] == "posted"
    with eng.connect() as conn:
        invoice = conn.execute(select(sales_t.invoice.c.number).order_by(
            sales_t.invoice.c.number.desc())).scalars().first()
    assert _invoice_line(eng, invoice)["amount"] == count * LIST
    assert _on_hand(eng, "Pear Chutney")[0] == START - count


# ---------------------------------------------------------------- a case price worked back from a kept price

NOT_EXACT = D("10.01")   # for one case: 0.6256 for one each, and 16 x 0.6256 = 10.0096, not 10.01
EXACT = D("35.20")       # for one case: 2.20 for one each, exactly


def _invoiced(eng, owner, count, case_price, **more) -> str:
    return _post(eng, owner, "create_invoice", {"customer": ACME, **more, "items": [
        {"item": "Pear Chutney", "quantity": str(count), "unit": CASE, "rate": str(case_price)}]})["data"]["number"]


def _credit_card(eng, owner, number, count) -> dict:
    return _card(eng, owner, "create_credit_note", {"invoice": number, "items": [
        {"item": "Pear Chutney", "quantity": str(count), "unit": CASE}]})


def test_a_credit_in_cases_shows_the_case_price_only_when_count_times_it_is_the_amount(books):
    eng, owner = books
    _stocked(eng, owner)
    # 10 cases at 10.01 keep 0.6256 for one each; one case back is 10.01, and 1 x 10.0096 is not 10.01: no price
    card = _credit_card(eng, owner, _invoiced(eng, owner, 10, NOT_EXACT), 1)
    assert _items(card, "Credit") == [f"line 1: 16 x Pear Chutney @ 0.6256 = 10.01 (1 {CASE})"]
    figures = _figures(card, "Credit")[0]
    assert figures[1:] == ["10.01", "1"] and "10.0096" not in figures
    # 6 cases at 35.20 keep 2.20 for one each, and 6 x 35.20 is 211.20: the price stays
    card = _credit_card(eng, owner, _invoiced(eng, owner, 6, EXACT), 6)
    assert _items(card, "Credit") == [f"line 1: 96 x Pear Chutney @ 2.20 = 211.20 (6 {CASE} at 35.20)"]
    assert _figures(card, "Credit") == [["2.20", "211.20", "6", "35.20"]]


def test_a_credit_in_cases_of_a_discounted_invoice_checks_the_case_price_before_the_discount(books):
    eng, owner = books
    _stocked(eng, owner)
    # 6 cases at 35.20 less 10%: one case back is 31.68 after the discount, and 35.20 before it: the price stays
    card = _credit_card(eng, owner, _invoiced(eng, owner, 6, EXACT, discount_percent="10"), 1)
    assert _items(card, "Credit") == [f"line 1: 16 x Pear Chutney @ 2.20 = 31.68 (1 {CASE} at 35.20)"]
    assert _figures(card, "Credit") == [["2.20", "31.68", "1", "35.20"]]
    # 10 cases at 10.01 less 10%: 1 x 10.0096 is not the 10.01 of the line before the discount either
    card = _credit_card(eng, owner, _invoiced(eng, owner, 10, NOT_EXACT, discount_percent="10"), 1)
    assert _items(card, "Credit") == [f"line 1: 16 x Pear Chutney @ 0.6256 = 9.01 (1 {CASE})"]
    assert _figures(card, "Credit") == [["0.6256", "9.01", "1"]]


def test_a_changed_order_in_cases_shows_the_case_price_only_when_count_times_it_is_the_amount(books):
    eng, owner = books
    _stocked(eng, owner)
    number = _post(eng, owner, "create_sales_order", {"customer": ACME, "items": [
        {"item": "Pear Chutney", "quantity": "10", "unit": CASE, "rate": str(NOT_EXACT)}]})["data"]["number"]
    card = _card(eng, owner, "change_sales_order", {"order": number, "items": [
        {"item": "Pear Chutney", "quantity": "1", "unit": CASE}]})
    assert _items(card) == [f"16 x Pear Chutney @ 0.6256 = 10.01 (1 {CASE})"]
    figures = _figures(card)[0]
    assert figures[1:] == ["10.01", "1"] and "10.0096" not in figures
    _approve(eng, owner, card)
    assert _order_lines(eng, number) == [{"quantity": D("16"), "rate": D("0.6256"), "amount": D("10.01"),
                                          "total": D("10.01")}]
    number = _post(eng, owner, "create_sales_order", {"customer": ACME, "items": [
        {"item": "Pear Chutney", "quantity": "6", "unit": CASE, "rate": str(EXACT)}]})["data"]["number"]
    card = _card(eng, owner, "change_sales_order", {"order": number, "items": [
        {"item": "Pear Chutney", "quantity": "5", "unit": CASE}]})
    assert _items(card) == [f"80 x Pear Chutney @ 2.20 = 176.00 (5 {CASE} at 35.20)"]
    assert _figures(card) == [["2.20", "176.00", "5", "35.20"]]


def _paste(eng, owner) -> None:
    """An item whose list price of one each has 4 places: 0.6256, so a case of 16 is not an exact price."""
    _post(eng, owner, "add_item", {"name": "Quince Paste", "price": "0.6256", "unit": "each", "kind": "stock",
                                   "valuation_method": "moving_average"})
    _post(eng, owner, "set_item_units", {"item": "Quince Paste", "purchase_unit": CASE})
    _post(eng, owner, "record_opening_stock", {"lines": [
        {"item": "Quince Paste", "warehouse": "Main Warehouse", "quantity": "500", "rate": "0.30"}]})


def test_an_invoice_and_a_repeating_invoice_in_cases_with_no_price_show_no_case_price_that_is_not_exact(books):
    eng, owner = books
    _stocked(eng, owner)
    _paste(eng, owner)
    line = {"item": "Quince Paste", "quantity": "1", "unit": CASE}
    card = _card(eng, owner, "create_invoice", {"customer": ACME, "items": [line]})
    assert _items(card) == [f"16 x Quince Paste @ 0.6256 = 10.01 (1 {CASE})"]
    assert _figures(card) == [["0.6256", "10.01", "1"]]
    card = _card(eng, owner, "create_recurring_invoice", {"customer": ACME, "unit": "month", "items": [line]})
    assert _items(card) == [f"16 x Quince Paste @ 0.6256 = 10.01 (1 {CASE})"]
    assert _figures(card) == [["0.6256", "10.01", "1"]]
    number = _approve(eng, owner, card)["data"]["number"]
    # the change of the schedule works the price back from the kept price the same way
    card = _card(eng, owner, "change_recurring_invoice", {"recurring": number, "items": [
        {"item": "Quince Paste", "quantity": "2", "unit": CASE}]})
    assert _items(card) == [f"32 x Quince Paste @ 0.6256 = 20.02 (2 {CASE})"]
    # two cases of Pear Chutney at its list price are exact: the price of a case is shown
    card = _card(eng, owner, "create_recurring_invoice", {"customer": ACME, "unit": "month", "items": [
        {"item": "Pear Chutney", "quantity": "2", "unit": CASE}]})
    assert _items(card) == [f"32 x Pear Chutney @ {fmt_rate(LIST)} = {fmt(32 * LIST)} (2 {CASE} at "
                            f"{fmt_rate(LIST * FACTOR)})"]

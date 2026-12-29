"""An order and a quote keep whether the customer's price list gave the rate of a line, and the invoice made from
them chooses its tax by it: a list price of 14.40 before tax gets 2.88 on top (17.28), never the 2.40 that is in the
item's own price of 14.40 with the tax in it.

Stark Manufacturing in USD with the prices of a shop that quotes with the tax in: Candle, a service at 14.40 with
"VAT in" (20% in the price) held as a pair with "VAT" (20% on top), and the normal tax of the books "VAT". Acme buys
at the "Trade" list, where a Candle is 14.40 too.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select, text, update

from erpclaw_core import door
from erpclaw_sales import tables as sales_t
from erpclaw_sales_quotes import tables as quote_t

from tests.sales_stock.test_bill_delivered_order import (ACME, _approve, _card, _deliver, _post, _rows,
                                                         books)  # noqa: F401 (the books fixture)
from tests.sales_stock.test_invoice_item_tax import _hold
from tests.sales_stock.test_second_issue_asks import _limit, _quote, _within

D = Decimal
OWN = "is the item's own price"  # the start of the sentence on an own price, whatever the figures


@pytest.fixture
def shop(books):
    eng, owner = books
    _post(eng, owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"})
    _post(eng, owner, "add_tax_rate", {"name": "VAT in", "kind": "sale", "rate": "20", "price_included": True})
    _post(eng, owner, "add_item", {"name": "Candle", "price": "14.40", "unit": "each", "kind": "service"})
    _hold(eng, owner, ["Candle"], ["VAT in/VAT"], price_includes_tax=True)
    _hold(eng, owner, None, ["VAT"])
    _post(eng, owner, "set_item_price", {"price_list": "Trade", "item": "Candle", "rate": "14.40"})
    _post(eng, owner, "set_customer_price_list", {"customer": ACME, "price_list": "Trade"})
    return eng, owner


def _marks(eng) -> dict[str, list[str | None]]:
    """The mark of each order line and each quote line, in line order, by the number of its document."""
    out: dict[str, list[str | None]] = {}
    with eng.connect() as conn:
        for number, line_no, revision, listed in conn.execute(
                select(sales_t.order.c.number, sales_t.order_line.c.line_no, sales_t.order_line.c.revision,
                       sales_t.order_line.c.listed).join(
                    sales_t.order, sales_t.order.c.id == sales_t.order_line.c.order_id).order_by(
                    sales_t.order.c.number, sales_t.order_line.c.revision, sales_t.order_line.c.line_no)):
            out.setdefault(f"{number} r{revision}", []).append(listed)
        for number, listed in conn.execute(
                select(quote_t.estimate.c.number, quote_t.estimate_line.c.listed).join(
                    quote_t.estimate, quote_t.estimate.c.id == quote_t.estimate_line.c.estimate_id).order_by(
                    quote_t.estimate.c.number, quote_t.estimate_line.c.line_no)):
            out.setdefault(number, []).append(listed)
    return out


def _forget_marks(eng) -> None:
    """Make the lines look as they did before the mark: empty."""
    with eng.begin() as conn:
        for table in (sales_t.order_line, quote_t.estimate_line):
            postgres = conn.dialect.name == "postgresql"
            if postgres:  # the lines of a document are refused an update: the rows of before are written by hand
                conn.execute(text(f'ALTER TABLE "{table.name}" DISABLE TRIGGER USER'))
            conn.execute(update(table).values(listed=None))
            if postgres:
                conn.execute(text(f'ALTER TABLE "{table.name}" ENABLE TRIGGER USER'))


def _tax(eng, number: str) -> Decimal:
    with eng.connect() as conn:
        inv = conn.execute(select(sales_t.invoice.c.total, sales_t.invoice.c.id).where(
            sales_t.invoice.c.number == number)).one()
        lines = conn.execute(select(sales_t.invoice_line.c.amount).where(
            sales_t.invoice_line.c.invoice_id == inv.id)).scalars().all()
    return D(inv.total) - sum((D(a) for a in lines), D(0))


def _order_of_candles(eng, owner, quantity=1, **more) -> str:
    return _post(eng, owner, "create_sales_order", {
        "customer": ACME, "items": [{"item": "Candle", "quantity": quantity, **more}]})["data"]["number"]


# ---------------------------------------------------------------- the mark is written

def test_the_mark_says_where_the_rate_of_each_line_came_from(shop):
    eng, owner = shop
    # an order: one line the list priced, one at a rate that was said (it is not the list's)
    _post(eng, owner, "add_item", {"name": "Wick", "price": "2.00", "unit": "each", "kind": "service"})
    first = _post(eng, owner, "create_sales_order", {"customer": ACME, "items": [
        {"item": "Candle", "quantity": 1}, {"item": "Wick", "quantity": 1, "rate": "2.50"},
        {"item": "Wick", "quantity": 2}]})["data"]["number"]
    assert _marks(eng)[f"{first} r1"] == ["yes", "no", "no"]  # Wick is on no list: its own rate
    # a quote
    quote = _post(eng, owner, "create_estimate", {"customer": ACME, "items": [
        {"item": "Candle", "quantity": 2}, {"item": "Candle", "quantity": 1, "rate": "14.40"}]})["data"]["number"]
    assert _marks(eng)[quote] == ["yes", "no"]
    # a customer on no list: every line is "no"
    _post(eng, owner, "add_customer", {"name": "Walk-in"})
    other = _post(eng, owner, "create_sales_order", {"customer": "Walk-in", "items": [
        {"item": "Candle", "quantity": 1}]})["data"]["number"]
    assert _marks(eng)[f"{other} r1"] == ["no"]


def test_a_changed_order_keeps_the_mark_of_a_kept_line_and_marks_a_new_line(shop):
    eng, owner = shop
    _post(eng, owner, "add_item", {"name": "Wick", "price": "2.00", "unit": "each", "kind": "service"})
    number = _post(eng, owner, "create_sales_order", {"customer": ACME, "items": [
        {"item": "Candle", "quantity": 1}]})["data"]["number"]
    _post(eng, owner, "change_sales_order", {"order": number, "items": [
        {"item": "Candle", "quantity": 3}, {"item": "Wick", "quantity": 4}]})
    marks = _marks(eng)
    assert marks[f"{number} r1"] == ["yes"] and marks[f"{number} r2"] == ["yes", "no"]
    # the list moves; a kept line keeps what it held, a line from before the mark stays empty
    _forget_marks(eng)
    _post(eng, owner, "change_sales_order", {"order": number, "items": [
        {"item": "Candle", "quantity": 5}, {"item": "Wick", "quantity": 4}]})
    assert _marks(eng)[f"{number} r3"] == [None, None]


def test_an_imported_order_marks_its_lines(shop):
    from erpclaw_core.common import company_ctx
    from erpclaw_sales import order_import

    eng, owner = shop
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        from erpclaw_core.masters import find_customer, find_item
        customer, item = find_customer(ctx, ACME), find_item(ctx, "Candle")
        from erpclaw_sales import service, stock_sales
        priced, net = service.price_lines(ctx, [(item, D(2))], customer_id=customer["id"])
        stock_sales.create_order(ctx, customer, priced, net, ctx.today, None, import_ref="OLD-1")
    assert _marks(eng)["SO-2026-00001 r1"] == ["yes"]


# ---------------------------------------------------------------- an invoice reads it

def _candle_invoice_from_order(eng, owner, number) -> dict:
    _deliver(eng, owner, number)
    _limit(eng, owner)
    return _within(eng, owner, "create_invoice", {"customer": ACME, "order": number})


def test_an_order_at_the_list_price_gets_the_tax_on_top(shop):
    eng, owner = shop
    number = _order_of_candles(eng, owner)
    assert _marks(eng)[f"{number} r1"] == ["yes"]
    out = _candle_invoice_from_order(eng, owner, number)
    assert out["data"]["total"] == "17.28"
    assert _tax(eng, out["data"]["number"]) == D("2.88")
    assert "The order said 14.40. With VAT on top this invoice is 17.28." in out["text"]
    assert OWN not in out["text"]


def test_a_quote_at_the_list_price_gets_the_tax_on_top(shop):
    eng, owner = shop
    quote = _post(eng, owner, "create_estimate", {"customer": ACME, "items": [{"item": "Candle", "quantity": 1}]})[
        "data"]["number"]
    assert _marks(eng)[quote] == ["yes"]
    _limit(eng, owner)
    out = _within(eng, owner, "convert_estimate", {"estimate": quote})
    assert out["data"]["total"] == "17.28"
    assert _tax(eng, out["data"]["number"]) == D("2.88")
    assert "The quote said 14.40. With VAT on top this invoice is 17.28." in out["text"]


def test_a_changed_order_at_the_list_price_gets_the_tax_on_top(shop):
    eng, owner = shop
    number = _order_of_candles(eng, owner)
    _post(eng, owner, "change_sales_order", {"order": number, "items": [{"item": "Candle", "quantity": 2}]})
    out = _candle_invoice_from_order(eng, owner, number)
    assert out["data"]["total"] == "34.56"
    assert _tax(eng, out["data"]["number"]) == D("5.76")


def test_an_order_at_a_said_rate_that_is_the_own_price_has_the_tax_in_it(shop):
    eng, owner = shop
    number = _order_of_candles(eng, owner, rate="14.40")  # said, not the list's
    assert _marks(eng)[f"{number} r1"] == ["no"]
    out = _candle_invoice_from_order(eng, owner, number)
    assert out["data"]["total"] == "14.40"
    assert _tax(eng, out["data"]["number"]) == D("0.00")  # the tax is in the price
    assert "Candle: 14.40 is the item's own price, so VAT in is in it (2.40 on this line)." in out["text"]


def test_an_order_from_before_the_mark_is_read_as_the_own_price_and_says_so(shop):
    eng, owner = shop
    number = _order_of_candles(eng, owner)
    _forget_marks(eng)
    out = _candle_invoice_from_order(eng, owner, number)
    assert out["data"]["total"] == "14.40"  # as an invoice of before did: 2.40 is in the 14.40
    assert "Candle: 14.40 is the item's own price, so VAT in is in it (2.40 on this line)." in out["text"]


def test_a_quote_from_before_the_mark_is_read_as_the_own_price_and_says_so(shop):
    eng, owner = shop
    quote = _post(eng, owner, "create_estimate", {"customer": ACME, "items": [{"item": "Candle", "quantity": 1}]})[
        "data"]["number"]
    _forget_marks(eng)
    _limit(eng, owner)
    out = _within(eng, owner, "convert_estimate", {"estimate": quote})
    assert out["data"]["total"] == "14.40"
    assert "Candle: 14.40 is the item's own price, so VAT in is in it (2.40 on this line)." in out["text"]


# ---------------------------------------------------------------- a deposit comes off the invoice of a quote

def _quote_with_deposit(eng, owner) -> str:
    _post(eng, owner, "add_account", {"name": "Customer Deposits", "parent": "2000", "number": "2160"})
    quote = _post(eng, owner, "create_estimate", {"customer": ACME, "items": [{"item": "Candle", "quantity": 10}]})[
        "data"]["number"]
    deposit = _post(eng, owner, "request_deposit", {"estimate": quote, "percent": "20", "account": "2160",
                                                    "taxes": ["VAT"]})
    assert deposit["data"]["total"] == "34.56"  # 28.80 and 5.76 of tax
    return quote


def test_a_deposit_keeps_the_told_words_of_the_invoice_of_a_list_priced_quote(shop):
    eng, owner = shop
    quote = _quote_with_deposit(eng, owner)
    _limit(eng, owner)
    out = _within(eng, owner, "convert_estimate", {"estimate": quote})
    assert out["data"]["total"] == "138.24"  # 172.80 less the deposit with its tax
    assert "The quote said 144.00. With VAT on top the goods are 172.80." in out["text"]
    assert out["data"]["tax_notes"] == ["The quote said 144.00. With VAT on top the goods are 172.80."]
    assert OWN not in out["text"]


def test_a_deposit_keeps_the_told_words_of_the_invoice_of_a_quote_from_before_the_mark(shop):
    eng, owner = shop
    quote = _quote_with_deposit(eng, owner)
    _forget_marks(eng)
    _limit(eng, owner)
    out = _within(eng, owner, "convert_estimate", {"estimate": quote})
    assert out["data"]["total"] == "109.44"  # 144.00 less the deposit of 28.80 and the 5.76 of its tax
    assert "Candle: 14.40 is the item's own price, so VAT in is in it (24.00 on this line)." in out["text"]


# ---------------------------------------------------------------- a draft keeps no mark

def test_a_draft_of_a_list_priced_quote_names_its_tax_when_it_is_submitted(shop):
    eng, owner = shop
    quote = _post(eng, owner, "create_estimate", {"customer": ACME, "items": [{"item": "Candle", "quantity": 1}]})[
        "data"]["number"]
    _limit(eng, owner)
    draft = _within(eng, owner, "convert_estimate", {"estimate": quote, "submit": False})["data"]["number"]
    out = _within(eng, owner, "submit_invoice", {"invoice": draft})
    assert out["data"]["total"] == "17.28"
    assert _tax(eng, draft) == D("2.88")
    assert "VAT on Candle, as named." in out["text"]


def test_a_plain_draft_at_the_list_price_names_its_tax_when_it_is_submitted(shop):
    eng, owner = shop
    draft = _post(eng, owner, "create_invoice", {
        "customer": ACME, "items": [{"item": "Candle", "quantity": 1}], "submit": False})["data"]["number"]
    out = _post(eng, owner, "submit_invoice", {"invoice": draft})
    assert out["data"]["total"] == "17.28"
    assert _tax(eng, draft) == D("2.88")
    assert "VAT on Candle, as named." in out["text"]

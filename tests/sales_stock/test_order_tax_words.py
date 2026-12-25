"""The card and the paper of an order and of a quote say where the tax comes when they are invoiced; the card of a
deposit says when it names no tax; the card of a discount after the invoice says that the tax stays.

The books of test_kept_price_tax (Candle at 14.40 with "VAT in" held as a pair with "VAT", normal tax "VAT", Acme on the
"Trade" list), and Stark Manufacturing's Steel Beam at 50.00 holding "VAT" 20% on top for the discount.
"""
from __future__ import annotations

from decimal import Decimal

from erpclaw_core import door

from tests.sales_stock.test_bill_delivered_order import (ACME, _approve, _card, _post, _rows, _warnings,
                                                         books)  # noqa: F401 (the books fixture)
from tests.sales_stock.test_invoice_item_tax import _hold, _taxes
from tests.sales_stock.test_kept_price_tax import _order_of_candles, shop  # noqa: F401 (the shop fixture)
from tests.sales_stock.test_second_issue_asks import _quote

D = Decimal
ON_TOP = "VAT comes on top on the invoice."
IN_PRICES = "VAT in is in these prices."


def _notes(card) -> list[str]:
    return [value for label, value in _rows(card) if label == "Tax note"]


def test_the_card_of_an_order_says_where_the_tax_comes(shop):
    eng, owner = shop
    listed = {"customer": ACME, "items": [{"item": "Candle", "quantity": 2}]}
    assert _notes(_card(eng, owner, "create_sales_order", listed)) == [ON_TOP]
    said = {"customer": ACME, "items": [{"item": "Candle", "quantity": 2, "rate": "14.40"}]}
    assert _notes(_card(eng, owner, "create_sales_order", said)) == [IN_PRICES]
    both = {"customer": ACME, "items": [{"item": "Candle", "quantity": 1},
                                        {"item": "Candle", "quantity": 1, "rate": "14.40"}]}
    assert _notes(_card(eng, owner, "create_sales_order", both)) == [ON_TOP, IN_PRICES]
    # the row "Tax" of the card is as it was
    assert ["Tax", "No tax on any line."] in _rows(_card(eng, owner, "create_sales_order", listed))


def test_the_card_of_a_changed_order_says_where_the_tax_comes(shop):
    eng, owner = shop
    number = _order_of_candles(eng, owner)
    card = _card(eng, owner, "change_sales_order", {"order": number, "items": [{"item": "Candle", "quantity": 3}]})
    assert _notes(card) == [ON_TOP]


def test_the_paper_of_an_order_says_where_the_tax_comes(shop):
    eng, owner = shop
    number = _order_of_candles(eng, owner)
    out = door.act(eng, "get_sales_order_document", {"order": number}, owner)
    assert out["kind"] == "read", out
    assert ON_TOP in out["text"] and out["data"]["tax_words"] == [ON_TOP]
    html = door.act(eng, "get_sales_order_document", {"order": number, "format": "html"}, owner)
    assert ON_TOP in html["data"]["html"]


def test_the_card_and_the_paper_of_a_quote_say_where_the_tax_comes(shop):
    eng, owner = shop
    fields = {"customer": ACME, "items": [{"item": "Candle", "quantity": 2}]}
    assert _notes(_card(eng, owner, "create_estimate", fields)) == [ON_TOP]
    number = _approve(eng, owner, _card(eng, owner, "create_estimate", fields))["data"]["number"]
    out = door.act(eng, "get_estimate_document", {"estimate": number}, owner)
    assert out["kind"] == "read", out
    assert ON_TOP in out["text"] and out["data"]["tax_words"] == [ON_TOP]
    card = _card(eng, owner, "change_estimate", {"estimate": number, "items": [
        {"item": "Candle", "quantity": 3, "rate": "14.40"}]})
    assert _notes(card) == [IN_PRICES]


def test_books_where_no_item_holds_a_tax_say_nothing_on_an_order_or_a_quote(books):
    eng, owner = books
    _taxes(eng, owner, "VAT")  # a tax in the books, but none held and no normal tax: the invoice asks, no form is known
    card = _card(eng, owner, "create_sales_order", {"customer": ACME, "items": [{"item": "Steel Beam", "quantity": 1}]})
    assert _notes(card) == []
    number = _approve(eng, owner, _card(eng, owner, "create_estimate", {
        "customer": ACME, "items": [{"item": "Steel Beam", "quantity": 1}]}))["data"]["number"]
    out = door.act(eng, "get_estimate_document", {"estimate": number}, owner)
    assert "tax_words" not in out["data"]


def test_a_deposit_that_names_no_tax_in_books_that_charge_one_says_so(books):
    eng, owner = books
    _taxes(eng, owner, "VAT")
    _post(eng, owner, "add_account", {"name": "Customer Deposits", "parent": "2000", "number": "2160"})
    quote = _quote(eng, owner, Steel_Beam=2)
    said = "No tax on this deposit. If tax is due now, name it."
    card = _card(eng, owner, "request_deposit", {"estimate": quote, "percent": "10", "account": "2160"})
    assert _warnings(card) == [said]
    card = _card(eng, owner, "request_deposit", {"estimate": quote, "percent": "10", "account": "2160",
                                                 "taxes": ["VAT"]})
    assert _warnings(card) == []


def test_a_deposit_in_books_with_no_tax_has_no_word(books):
    eng, owner = books
    _post(eng, owner, "add_account", {"name": "Customer Deposits", "parent": "2000", "number": "2160"})
    quote = _quote(eng, owner, Steel_Beam=2)
    card = _card(eng, owner, "request_deposit", {"estimate": quote, "percent": "10", "account": "2160"})
    assert _warnings(card) == []


def test_a_discount_after_the_invoice_says_that_the_tax_stays(books):
    eng, owner = books
    _post(eng, owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"})
    _hold(eng, owner, ["Steel Beam"], ["VAT"])
    number = _approve(eng, owner, _card(eng, owner, "create_invoice", {
        "customer": ACME, "items": [{"item": "Steel Beam", "quantity": 2}]}))["data"]["number"]  # 100.00 and 20.00
    card = _card(eng, owner, "apply_invoice_discount", {"invoice": number, "amount": "12.00"})
    rows = _rows(card)
    assert ["Owed before the discount", "120.00 USD"] in rows
    assert "Net" not in [label for label, _ in rows]
    assert ["Tax note", "The tax of this invoice stays 20.00. To lower it too, use a credit note."] in rows
    # an invoice with no tax has no such word
    plain = _approve(eng, owner, _card(eng, owner, "create_invoice", {
        "customer": ACME, "items": [{"item": "Copper Wire", "quantity": 1, "no_tax": True}]}))["data"]["number"]
    assert "Tax note" not in [label for label, _ in _rows(_card(eng, owner, "apply_invoice_discount",
                                                                 {"invoice": plain, "amount": "2.00"}))]

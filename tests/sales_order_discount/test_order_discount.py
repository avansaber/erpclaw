"""A discount on a sales order at creation, through the door on fresh made-up books.

`create_sales_order` takes a percent or a fixed discount with the creation-path rule: the card shows Net and
Discount above the reduced Total, each line stays at the item's rate, and the stored total is the net less the
discount. Without a discount the card is today's. A customer with no shipping row gets no ship-to line. The
create card declares the order total as its approval amount.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import erpclaw_sales as sales
from erpclaw_core.common import company_ctx
from erpclaw_sales import orders

from discount_order_books import _labels, _order, _order_lines, _play, _refuse, _rows, books  # noqa: F401

D = Decimal


def test_percent_discount_at_creation(books, monkeypatch):
    eng, owner = books
    card, posted = _play(eng, owner, "create_sales_order",
                         {"customer": "Initech",
                          "items": [{"item": "Circuit Board", "quantity": "4"}],
                          "delivery_date": "2026-11-22",
                          "discount_percent": 10},
                         monkeypatch)
    figures = _rows(card)
    assert figures["Item"] == ["45.00", "180.00"], figures
    assert figures["Net"] == ["180.00"], figures
    assert figures["Discount"] == ["18.00"], figures
    assert figures["Total"] == ["162.00"], figures
    assert posted["data"] == {"number": "SO-2026-00001", "total": "162.00"}
    order = _order(eng, "SO-2026-00001")
    assert order["total"] == D("162.00")
    assert (order["discount_percent"], order["discount_amount"]) == (D("10"), D("18.00"))
    assert [(ln["quantity"], ln["rate"], ln["amount"]) for ln in _order_lines(eng, order["id"])] == [
        (D("4"), D("45.00"), D("180.00"))]


def test_fixed_discount_at_creation(books, monkeypatch):
    eng, owner = books
    card, posted = _play(eng, owner, "create_sales_order",
                         {"customer": "Initech",
                          "items": [{"item": "Circuit Board", "quantity": "2"}],
                          "delivery_date": "2026-11-22",
                          "discount_amount": "20.00"},
                         monkeypatch)
    figures = _rows(card)
    assert figures["Item"] == ["45.00", "90.00"], figures
    assert figures["Net"] == ["90.00"], figures
    assert figures["Discount"] == ["20.00"], figures
    assert figures["Total"] == ["70.00"], figures
    assert posted["data"]["total"] == "70.00"
    order = _order(eng, posted["data"]["number"])
    assert order["total"] == D("70.00")
    assert (order["discount_percent"], order["discount_amount"]) == (None, D("20.00"))


def _creation(args):
    return {"customer": "Initech", "items": [{"item": "Circuit Board", "quantity": "2"}],
            "delivery_date": "2026-11-22", **args}


def test_percent_and_amount_together_are_refused(books):
    eng, owner = books
    refused = _refuse(eng, owner, "create_sales_order",
                      _creation({"discount_percent": 10, "discount_amount": "5.00"}))
    assert refused["code"] == "discount_both"


def test_zero_and_hundred_percent_are_refused(books):
    eng, owner = books
    for percent in (0, 100, 150):
        refused = _refuse(eng, owner, "create_sales_order", _creation({"discount_percent": percent}))
        assert refused["code"] == "discount_bad_percent", percent


def test_amount_at_or_above_net_is_refused(books):
    eng, owner = books
    for amount in ("90.00", "200.00"):
        refused = _refuse(eng, owner, "create_sales_order", _creation({"discount_amount": amount}))
        assert refused["code"] == "discount_exceeds_total", amount


def test_order_without_discount_shows_todays_card(books, monkeypatch):
    eng, owner = books
    card, posted = _play(eng, owner, "create_sales_order", _creation({}), monkeypatch)
    figures = _rows(card)
    assert figures["Item"] == ["45.00", "90.00"], figures
    assert figures["Total"] == ["90.00"], figures
    assert "Net" not in figures and "Discount" not in figures, figures
    assert posted["data"]["total"] == "90.00"
    order = _order(eng, posted["data"]["number"])
    assert order["total"] == D("90.00")
    assert (order["discount_percent"], order["discount_amount"]) == (None, None)


def test_create_card_declares_the_order_total_for_approval(engine):
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        assert orders.DECLARES == {"approval_amounts": ["create_sales_order"]}
        plain = sales.preview_sales_order(ctx, sales.CreateSalesOrder(
            customer="Acme Corporation", items=[{"item": "Copper Wire", "quantity": 5}],
            delivery_date=date(2026, 10, 27)))
        assert plain.needs.amount == D("140.00")
        cut = sales.preview_sales_order(ctx, sales.CreateSalesOrder(
            customer="Acme Corporation", items=[{"item": "Copper Wire", "quantity": 5}],
            delivery_date=date(2026, 10, 27), discount_percent=10))
        assert cut.needs.amount == D("126.00")


def test_customer_without_shipping_row_gets_no_ship_to_line(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "set_billing_address",
          {"customer": "Initech", "address_line1": "1 Market Street", "city": "Springfield",
           "postcode": "12345", "country": "US"},
          monkeypatch)
    card, posted = _play(eng, owner, "create_sales_order", _creation({}), monkeypatch)
    assert "Ship to" not in _labels(card), _labels(card)
    assert _order(eng, posted["data"]["number"])["ship_to_address_id"] is None

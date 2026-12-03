"""A cancelled order is never delivered or invoiced.

Delivering it and invoicing it are refused with the order's number, before the reads that would otherwise
answer (nothing left to deliver or invoice) and before the stock checks; a delivery planned before the cancel
is refused under the order's lock; recomputing its status leaves it alone.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from erpclaw_core.common import Refusal
from erpclaw_sales import stock_sales as ss

from cancel_books import CANCEL, books, ctx_of, item_row, order_row, play, refuse, take_order  # noqa: F401

D = Decimal
CANCELLED_TEXT = "SO-2026-00001 is cancelled; nothing on it can be delivered or invoiced."


def _cancelled(eng, owner, monkeypatch, item="Copper Wire"):
    number = take_order(eng, owner, monkeypatch, "Acme Corporation", item, "2", "2026-11-20")
    play(eng, owner, CANCEL, {"order": number}, monkeypatch)
    return order_row(eng, number)


def test_delivering_a_cancelled_order_is_refused(books, monkeypatch):
    eng, owner, _company = books
    _cancelled(eng, owner, monkeypatch)
    for fields in ({"order": "SO-2026-00001", "items": [{"item": "Copper Wire", "quantity": "1"}]},
                   {"order": "SO-2026-00001"}):
        refused = refuse(eng, owner, "deliver_order", fields)
        assert (refused["code"], refused["text"]) == ("order_cancelled", CANCELLED_TEXT), refused


def test_invoicing_a_cancelled_order_is_refused(books, monkeypatch):
    eng, owner, _company = books
    _cancelled(eng, owner, monkeypatch)
    refused = refuse(eng, owner, "create_invoice", {"customer": "Acme Corporation", "order": "SO-2026-00001"})
    assert (refused["code"], refused["text"]) == ("order_cancelled", CANCELLED_TEXT), refused


def test_the_refusal_comes_before_nothing_to_invoice(books, monkeypatch):
    eng, owner, company = books
    order = _cancelled(eng, owner, monkeypatch)
    with eng.connect() as conn:
        with pytest.raises(Refusal) as caught:
            ss.plan_order_invoice(ctx_of(conn, company), order)
    assert caught.value.code == "order_cancelled"  # without it, nothing_to_invoice: no delivery stands


def test_the_refusal_comes_before_nothing_to_deliver(books, monkeypatch):
    eng, owner, company = books
    order = _cancelled(eng, owner, monkeypatch)
    with eng.connect() as conn:
        ctx = ctx_of(conn, company)
        with pytest.raises(Refusal) as caught:
            ss.plan_delivery(ctx, order, [], ctx.today)
    assert caught.value.code == "order_cancelled"  # without it, nothing_to_deliver: nothing is asked


def test_the_refusal_comes_before_the_stock_checks(books, monkeypatch):
    eng, owner, company = books
    number = take_order(eng, owner, monkeypatch, "Acme Corporation", "Steel Beam", "1", "2026-11-20")
    beam = item_row(eng, company, "Steel Beam")
    asked = [(beam, D(1), None, {})]
    with eng.connect() as conn:
        ctx = ctx_of(conn, company)
        with pytest.raises(Refusal) as stock:
            ss.plan_delivery(ctx, order_row(eng, number), asked, ctx.today)
    assert stock.value.code != "order_cancelled"  # the stock checks refuse a live order: none was received
    play(eng, owner, CANCEL, {"order": number}, monkeypatch)
    with eng.connect() as conn:
        ctx = ctx_of(conn, company)
        with pytest.raises(Refusal) as caught:
            ss.plan_delivery(ctx, order_row(eng, number), asked, ctx.today)
    assert caught.value.code == "order_cancelled"


def test_a_delivery_planned_before_the_cancel_is_refused_under_the_lock(books, monkeypatch):
    eng, owner, company = books
    number = take_order(eng, owner, monkeypatch, "Hooli", "Copper Wire", "2", "2026-11-20")
    with eng.connect() as conn:
        ctx = ctx_of(conn, company)
        plan = ss.plan_delivery(ctx, order_row(eng, number), None, ctx.today)
    play(eng, owner, CANCEL, {"order": number}, monkeypatch)
    with eng.begin() as conn:
        with pytest.raises(Refusal) as caught:
            ss.deliver(ctx_of(conn, company), plan, None)
    assert (caught.value.code, caught.value.message) == ("order_cancelled", CANCELLED_TEXT)
    assert order_row(eng, number)["status"] == "cancelled"


def test_recomputing_the_status_leaves_a_cancelled_order(books, monkeypatch):
    eng, owner, company = books
    order = _cancelled(eng, owner, monkeypatch)
    with eng.begin() as conn:
        assert ss.set_order_status(ctx_of(conn, company), order) == "cancelled"
    assert order_row(eng, "SO-2026-00001")["status"] == "cancelled"

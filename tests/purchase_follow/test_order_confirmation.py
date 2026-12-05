"""The order confirmation card: its rows, figures, stored dates and refusals.

Played through the contract's own preview and commit, and once through the
card path for the operation-key read back.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import approvals
from erpclaw_core.common import Refusal
from erpclaw_core.contracts import moves_money
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_purchases import follow, order_reads
from erpclaw_purchases import order_tables as ot

from follow_setup import (SUPPLIER, WIRE, add_supplier, context, mark_sent, mark_status, plant_receipt, refresh,
                          stock_order)

CITY = "City Power"
DAY_15 = "2026-11-15"


def _inp(**fields):
    return follow.RecordOrderConfirmation.model_validate(fields)


def _figures(card) -> dict:
    out: dict[str, list] = {}
    for amount in card.amounts:
        if amount.where == "lines":
            out.setdefault(amount.label, []).append(amount.value)
    return out


def _stored(ctx, number: str) -> dict:
    return dict(ctx.conn.execute(select(ot.purchase_order).where(
        ot.purchase_order.c.company_id == ctx.company_id,
        ot.purchase_order.c.number == number)).mappings().one())


def test_confirmation_card_on_a_sent_order(engine, monkeypatch):
    """Four wires at 18 mailed 20 Oct: the card's rows and figures, the filled
    date, and the stored confirmation with the status confirmed."""
    monkeypatch.setenv("ERPCLAW_TODAY", DAY_15)
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx, CITY)
        order = stock_order(ctx, supplier=CITY, delivery="2026-11-25",
                            lines=[{"item": WIRE, "quantity": "4", "rate": "18.00"}])
        assert mark_sent(ctx, order, date(2026, 10, 20)) == "sent"
        shown = follow.preview_confirmation(ctx, _inp(order=order["number"], confirmation="SUP-991"))
        card = shown.card
        assert card.title == "Record an order confirmation"
        rows = {label: value for label, value in card.lines}
        assert rows["Order"] == order["number"]
        assert rows["Supplier"] == CITY
        assert rows["Confirmation"] == "SUP-991"
        assert rows["Total"] == "72.00 USD"
        assert rows["Still due"] == "4"
        assert card.books == ["Nothing is posted."]
        assert [(p["field"], p["value"]) for p in card.filled_in] == [("date", DAY_15)]
        assert _figures(card)["Total"] == ["72.00"]
        assert _figures(card)["Still due"] == ["4"]
        assert shown.needs is None
        out = follow.commit_confirmation(ctx, _inp(order=order["number"], confirmation="SUP-991"),
                                         "key-confirm-1")
        assert out.data == {"number": order["number"]}
        assert "SUP-991" in out.text and order["number"] in out.text
        stored = _stored(ctx, order["number"])
        assert (stored["confirmed_at"], stored["confirmation_no"], stored["status"]) == (
            date(2026, 11, 15), "SUP-991", "confirmed")
        read = order_reads.GetPurchaseOrder.model_validate({"order": order["number"]})
        got = order_reads.get_purchase_order(ctx, read)
        assert got.data["status"] == "confirmed"
        assert got.data["confirmation_no"] == "SUP-991"


def test_confirmation_on_an_order_with_a_receipt_keeps_its_status(engine, monkeypatch):
    """A second confirmation replaces the number and keeps the first date; the
    status never steps back."""
    monkeypatch.setenv("ERPCLAW_TODAY", DAY_15)
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        order = stock_order(ctx, lines=[{"item": WIRE, "quantity": "4", "rate": "18.00"}])
        mark_sent(ctx, order, date(2026, 10, 20))
        plant_receipt(ctx, order, "PRN-2026-00001", "2", rate="18.00")
        assert refresh(ctx, order) == "partly_received"
        follow.commit_confirmation(ctx, _inp(order=order["number"], confirmation="SUP-991"),
                                   "key-confirm-2")
        stored = _stored(ctx, order["number"])
        assert (stored["status"], stored["confirmed_at"], stored["confirmation_no"]) == (
            "partly_received", date(2026, 11, 15), "SUP-991")
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-16")
        ctx = context(conn)
        follow.commit_confirmation(ctx, _inp(order=order["number"], confirmation="SUP-992"),
                                   "key-confirm-3")
        again = _stored(ctx, order["number"])
        assert (again["status"], again["confirmed_at"], again["confirmation_no"]) == (
            "partly_received", date(2026, 11, 15), "SUP-992")


def test_confirmation_refused_on_final_orders_and_unknown_orders(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        cancelled = stock_order(ctx)
        mark_status(ctx, cancelled, "cancelled")
        with pytest.raises(Refusal) as caught:
            follow.preview_confirmation(ctx, _inp(order=cancelled["number"], confirmation="SUP-1"))
        assert caught.value.code == "order_cancelled"
        assert cancelled["number"] in caught.value.message
        closed = stock_order(ctx)
        mark_status(ctx, closed, "closed")
        with pytest.raises(Refusal) as caught:
            follow.commit_confirmation(ctx, _inp(order=closed["number"], confirmation="SUP-1"),
                                       "key-confirm-4")
        assert caught.value.code == "order_closed"
        with pytest.raises(Refusal) as caught:
            follow.preview_confirmation(ctx, _inp(order="PO-2026-00999", confirmation="SUP-1"))
        assert caught.value.code == "order_unknown"


def test_confirmation_read_set_and_key_read_back(engine):
    load_plugins()
    contract = REGISTRY.contracts["record_order_confirmation"]
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        order = stock_order(ctx)
        assert contract.find_by_operation_key(ctx, "no-such-key") is None
    card = approvals.propose(engine, contract, {"order": order["number"], "confirmation": "SUP-7"})
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    assert out.data == {"number": order["number"]}
    with engine.connect() as conn:
        ctx = context(conn)
        back = contract.find_by_operation_key(ctx, card.operation_key)
        assert back is not None and back.data == {"number": order["number"]}
        assert back.text == out.text
        rows = contract.read_set(ctx, _inp(order=order["number"], confirmation="SUP-7"))
        assert ("purchase_order", order["id"]) in rows
        assert ("party", order["supplier_id"]) in rows
        assert any(table == "purchase_order_line" for table, _ in rows)


def test_confirmation_moves_no_money_with_no_amounts():
    load_plugins()
    contract = REGISTRY.contracts["record_order_confirmation"]
    assert moves_money(contract) is False
    assert contract.amounts == ()
    assert follow.DECLARES["tool_areas"]["record_order_confirmation"].area == "purchase_orders"

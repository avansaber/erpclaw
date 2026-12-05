"""The follow-up lists: open purchase lines with lateness, and sent orders with no
confirmation.

Played against the figures of the rejected arrival, the late-lines list and
the unconfirmed order that waits 26 days.
"""
from __future__ import annotations

from datetime import date

import pytest

from erpclaw_core import contracts as core_contracts
from erpclaw_core import masters
from erpclaw_core.common import Refusal
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_purchases import follow

from follow_setup import (BOARD, DELIVERY, HOUSING, SUPPLIER, WIRE, add_supplier, commit_order, context,
                          mark_sent, plant_receipt, refresh, stock_order)

USD = "USD"
LATE_DAY = date(2026, 11, 15)


def _open(ctx, **fields):
    inp = follow.ListOpenPurchaseLines.model_validate(fields)
    return follow.list_open_purchase_lines(ctx, inp), inp


def _unconfirmed(ctx, **fields):
    inp = follow.ListUnconfirmedOrders.model_validate(fields)
    return follow.list_unconfirmed_orders(ctx, inp), inp


def _confirm(ctx, order: str, confirmation: str):
    inp = follow.RecordOrderConfirmation.model_validate({"order": order, "confirmation": confirmation})
    follow.preview_confirmation(ctx, inp)
    return follow.commit_confirmation(ctx, inp, f"key-confirm-{order}")


def test_open_lines_after_rejects_on_arrival(engine):
    """Ten boards ordered, ten in with two rejected: two still due at 60.00,
    expected 20 Nov, not late."""
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        order = stock_order(ctx)
        plant_receipt(ctx, order, "PRN-2026-00001", "8", rejected="2")
        assert refresh(ctx, order) == "partly_received"
        result, _ = _open(ctx)
        assert result.data["count"] == 1
        assert result.data["as_of"] == ctx.today.isoformat()
        [row] = result.data["lines"]
        assert row == {"order": order["number"], "line": 1, "item": BOARD, "ordered": "10",
                       "received": "8", "still_due": "2", "expected_date": "2026-11-20",
                       "late": False, "days_late": 0}
        assert core_contracts.check_answer(follow.LIST_OPEN_PURCHASE_LINES, result) == [
            {"what": "still_due_value", "of": f"{order['number']} line 1", "value": "60.00",
             "currency": USD}]


def test_late_only_and_days_late(engine):
    """Six housings due 10 Nov with two in, four wires due 20 Nov untouched:
    late only keeps the housings at five days late; the full list keeps both."""
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        first = stock_order(ctx, delivery="2026-11-10",
                            lines=[{"item": HOUSING, "quantity": "6", "rate": "66.00"}])
        plant_receipt(ctx, first, "PRN-2026-00001", "2", rate="66.00")
        assert refresh(ctx, first) == "partly_received"
        second = stock_order(ctx, lines=[{"item": WIRE, "quantity": "4", "rate": "18.00"}])
        late, _ = _open(ctx, late_only=True, as_of="2026-11-15")
        assert late.data["count"] == 1
        assert late.data["as_of"] == "2026-11-15"
        [row] = late.data["lines"]
        assert (row["order"], row["still_due"], row["late"], row["days_late"]) == (
            first["number"], "4", True, 5)
        assert core_contracts.check_answer(follow.LIST_OPEN_PURCHASE_LINES, late) == [
            {"what": "still_due_value", "of": f"{first['number']} line 1", "value": "264.00",
             "currency": USD}]
        everything, _ = _open(ctx, as_of="2026-11-15")
        assert everything.data["count"] == 2
        assert [(r["order"], r["late"]) for r in everything.data["lines"]] == [
            (first["number"], True), (second["number"], False)]
        assert core_contracts.check_answer(follow.LIST_OPEN_PURCHASE_LINES, everything) == [
            {"what": "still_due_value", "of": f"{first['number']} line 1", "value": "264.00",
             "currency": USD},
            {"what": "still_due_value", "of": f"{second['number']} line 1", "value": "72.00",
             "currency": USD}]


def test_past_as_of_reads_current_rows_and_says_so(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        stock_order(ctx)
        result, _ = _open(ctx, as_of="2026-10-20")
        assert result.data["count"] == 1
        assert result.data["as_of"] == "2026-10-20"
        assert "as they are now" in result.text


def test_open_lines_keep_stock_lines_of_live_orders_only(engine):
    """A service line, a fully received line and a closed order's line stay out;
    the supplier filter keeps one supplier's lines."""
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        add_supplier(ctx, "City Power")
        service = commit_order(ctx, {"supplier": SUPPLIER, "delivery_date": DELIVERY,
                                    "lines": [{"item": WIRE, "quantity": "4", "rate": "28.00",
                                               "account": "Electricity"}]})
        assert service["number"]
        received = stock_order(ctx, supplier="City Power")
        plant_receipt(ctx, received, "PRN-2026-00001", "10")
        assert refresh(ctx, received) == "received"
        open_order = stock_order(ctx, supplier="City Power",
                                 lines=[{"item": HOUSING, "quantity": "4", "rate": "18.00"}])
        result, _ = _open(ctx)
        assert [r["order"] for r in result.data["lines"]] == [open_order["number"]]
        assert result.data["lines"][0]["still_due"] == "4"
        filtered, _ = _open(ctx, supplier="City Power")
        assert [r["order"] for r in filtered.data["lines"]] == [open_order["number"]]
        assert "City Power" in filtered.text
        with pytest.raises(Refusal) as caught:
            _open(ctx, supplier="No Such Supplier")
        assert caught.value.code == "supplier_unknown"


def test_unconfirmed_order_waits_26_days_then_leaves_on_confirmation(engine):
    """Sent 20 Oct, read 15 Nov: 26 days waiting, past the 14-day mark. After
    the confirmation the order leaves the list."""
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx, "City Power")
        order = stock_order(ctx, supplier="City Power", delivery="2026-11-25",
                            lines=[{"item": WIRE, "quantity": "4", "rate": "18.00"}])
        assert mark_sent(ctx, order, date(2026, 10, 20)) == "sent"
        result, _ = _unconfirmed(ctx, as_of="2026-11-15")
        assert result.data["count"] == 1
        assert result.data["as_of"] == "2026-11-15"
        [row] = result.data["orders"]
        assert row == {"number": order["number"], "supplier": "City Power",
                       "sent_at": "2026-10-20", "waiting_days": 26, "past_14_days": True,
                       "total": "72.00"}
        assert core_contracts.check_answer(follow.LIST_UNCONFIRMED_ORDERS, result) == [
            {"what": "total", "of": order["number"], "value": "72.00", "currency": USD}]
        out = _confirm(ctx, order["number"], "SUP-991")
        assert out.data == {"number": order["number"]}
        again, _ = _unconfirmed(ctx, as_of="2026-11-15")
        assert again.data == {"count": 0, "as_of": "2026-11-15", "orders": []}
        assert again.amounts == []


def test_unconfirmed_keeps_an_order_with_a_receipt(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        order = stock_order(ctx)
        mark_sent(ctx, order, date(2026, 11, 1))
        plant_receipt(ctx, order, "PRN-2026-00001", "4")
        assert refresh(ctx, order) == "partly_received"
        result, _ = _unconfirmed(ctx, as_of="2026-11-15")
        assert [r["number"] for r in result.data["orders"]] == [order["number"]]
        assert result.data["orders"][0]["waiting_days"] == 14


def test_unconfirmed_marks_above_14_days_only(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        order = stock_order(ctx)
        mark_sent(ctx, order, date(2026, 11, 1))
        at_14, _ = _unconfirmed(ctx, as_of="2026-11-15")
        assert at_14.data["orders"][0]["past_14_days"] is False
        at_15, _ = _unconfirmed(ctx, as_of="2026-11-16")
        assert at_15.data["orders"][0]["past_14_days"] is True


def test_follow_lists_on_empty_books(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        opened, _ = _open(ctx)
        assert opened.data == {"count": 0, "as_of": ctx.today.isoformat(), "lines": []}
        assert opened.amounts == []
        missing, _ = _unconfirmed(ctx)
        assert missing.data == {"count": 0, "as_of": ctx.today.isoformat(), "orders": []}
        assert missing.amounts == []


def test_open_lines_seam_shape_and_filters(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        first = stock_order(ctx, lines=[{"item": BOARD, "quantity": "6", "rate": "30.00"},
                                        {"item": WIRE, "quantity": "4", "rate": "28.00"}])
        found = follow.open_lines(ctx)
        assert [(e["order"], e["line"]) for e in found] == [(first["number"], 1),
                                                            (first["number"], 2)]
        assert set(found[0]) == {"order", "line", "item", "warehouse", "ordered", "received", "open"}
        assert (found[0]["item"], found[0]["warehouse"]) == (BOARD, None)
        assert (found[0]["ordered"], found[0]["received"], found[0]["open"]) == (6, 0, 6)
        wire_id = masters.find_item(ctx, WIRE)["id"]
        narrowed = follow.open_lines(ctx, item_id=wire_id)
        assert [(e["order"], e["line"]) for e in narrowed] == [(first["number"], 2)]


def test_follow_reads_sit_in_the_purchase_orders_area():
    load_plugins()
    manifest = REGISTRY.plugins["purchases"].manifest
    for name, place in follow.DECLARES["tool_areas"].items():
        assert manifest.tool_areas[name] == place

"""record_bill names a line in its filled_in and refusal paths by the call's 0-based index.

lines.0.rate is the rate of the call's lines[0], as every other write's paths
read; the card's own words keep the 1-based line number ("Line 1"). Orders go
through the order card's own commit and receipt rows are fixed rows, so these
tests do not depend on the receive card; the bill goes through the door.
"""
from __future__ import annotations

import pytest

from erpclaw_core import door
from erpclaw_core.plugins import load_plugins

from match_cover_setup import (ACCOUNT, BOARD, CITY, DAY, FREIGHT, SUPPLIER, add_item,
                               add_supplier, context, plant_receipt, service_order,
                               set_tolerances, stock_order)


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY.isoformat())
    load_plugins()


def _line_pairs(card: dict) -> dict:
    return {pair["field"]: pair["value"] for pair in card["filled_in"]
            if pair["field"].startswith("lines.")}


def _stock(engine, received: str = "10") -> str:
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        order = stock_order(ctx)
        plant_receipt(ctx, order, "PRN-2026-00001", received)
    return order["number"]


def _service(engine) -> str:
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx, CITY)
        add_item(ctx, FREIGHT)
        order = service_order(ctx)
    return order["number"]


def _bill(engine, supplier: str, lines: list[dict]) -> dict:
    return door.act(engine, "record_bill", {"supplier": supplier, "date": DAY.isoformat(),
                                            "lines": lines}, door.person(engine))


def test_one_service_line_fills_in_lines_zero_order_and_rate(engine):
    order_number = _service(engine)
    card = _bill(engine, CITY, [{"item": FREIGHT, "quantity": "4"}])
    assert card["kind"] == "card", card
    assert _line_pairs(card) == {"lines.0.order": order_number, "lines.0.rate": "28.00"}


def test_one_stock_line_fills_in_every_pick_under_lines_zero(engine):
    order_number = _stock(engine)
    card = _bill(engine, SUPPLIER, [{"item": BOARD, "quantity": "4"}])
    assert card["kind"] == "card", card
    assert _line_pairs(card) == {"lines.0.order": order_number,
                                 "lines.0.receipt": "PRN-2026-00001",
                                 "lines.0.receipt_line": "1", "lines.0.rate": "30.00"}


def test_named_order_fills_in_only_the_rate_under_lines_zero(engine):
    order_number = _service(engine)
    card = _bill(engine, CITY, [{"item": FREIGHT, "quantity": "4", "order": order_number}])
    assert card["kind"] == "card", card
    assert _line_pairs(card) == {"lines.0.rate": "28.00"}


def test_a_goods_line_after_a_plain_line_is_lines_one(engine):
    order_number = _stock(engine)
    card = _bill(engine, SUPPLIER, [{"account": ACCOUNT, "amount": "15.00"},
                                    {"item": BOARD, "quantity": "4"}])
    assert card["kind"] == "card", card
    assert _line_pairs(card) == {"lines.1.order": order_number,
                                 "lines.1.receipt": "PRN-2026-00001",
                                 "lines.1.receipt_line": "1", "lines.1.rate": "30.00"}


def test_two_goods_lines_are_lines_zero_and_lines_one(engine):
    _stock(engine)
    card = _bill(engine, SUPPLIER, [{"item": BOARD, "quantity": "2", "rate": "30.00"},
                                    {"item": BOARD, "quantity": "2"}])
    assert card["kind"] == "card", card
    fields = set(_line_pairs(card))
    assert "lines.1.rate" in fields and "lines.0.rate" not in fields
    assert {field.split(".")[1] for field in fields} == {"0", "1"}
    assert not any(field.startswith("lines.2.") for field in fields)


def test_no_open_order_refusal_names_lines_zero(engine):
    with engine.begin() as conn:
        add_supplier(context(conn))
    out = _bill(engine, SUPPLIER, [{"item": BOARD, "quantity": "4"}])
    assert out["kind"] == "refusal" and out["code"] == "goods_line_no_order", out
    assert out["field"] == "lines.0.order"


def test_unreceived_stock_line_refusal_names_lines_zero_receipt(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        stock_order(ctx)
    out = _bill(engine, SUPPLIER, [{"item": BOARD, "quantity": "4"}])
    assert out["kind"] == "refusal" and out["code"] == "receipt_required", out
    assert out["field"] == "lines.0.receipt"


def test_unknown_receipt_refusal_names_lines_zero_receipt(engine):
    _stock(engine)
    out = _bill(engine, SUPPLIER, [{"item": BOARD, "quantity": "4", "receipt": "PRN-2026-00009"}])
    assert out["kind"] == "refusal" and out["code"] == "receipt_unknown", out
    assert out["field"] == "lines.0.receipt"


def test_receipt_on_a_service_line_refusal_names_lines_zero_receipt(engine):
    _service(engine)
    out = _bill(engine, CITY, [{"item": FREIGHT, "quantity": "4", "receipt": "PRN-2026-00001"}])
    assert out["kind"] == "refusal" and out["code"] == "service_line_no_receipt", out
    assert out["field"] == "lines.0.receipt"


def test_order_required_refusal_names_the_index_and_its_words_the_line_number(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx, CITY)
        set_tolerances(ctx, {"bill_needs_order": True})
    out = _bill(engine, CITY, [{"account": ACCOUNT, "amount": "15.00"}])
    assert out["kind"] == "refusal" and out["code"] == "order_required", out
    assert out["field"] == "lines.0.account"
    assert out["text"].startswith("Line 1 names an account")

"""Sheets on live books through the stocked helpers.

These use the count plan tables, the plan write and the registry entry for this write.
"""
import datetime as dt
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import approvals, ledger
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY
from erpclaw_stock import service as stock

D = Decimal
TODAY = "2026-11-15"


def _run(engine, name: str, args: dict):
    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


@pytest.fixture
def stocked(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        stock.create_warehouse(ctx, "Main Warehouse", default=True)
        for name, method in (("Circuit Board", "fifo"), ("Copper Wire", "moving_average"),
                             ("Motor Housing Unit", "fifo"), ("Widget", "fifo")):
            item = conn.execute(select(m.item.c.id).where(
                m.item.c.company_id == ctx.company_id, m.item.c.name == name)).scalar_one_or_none()
            if item is None:
                continue
            try:
                stock.make_stock_item(ctx, item, method)
            except Exception:
                pass
    _run(engine, "record_opening_stock", {"lines": [
        {"item": "Circuit Board", "warehouse": "Main Warehouse",
         "quantity": "40", "rate": "30.00"},
        {"item": "Copper Wire", "warehouse": "Main Warehouse",
         "quantity": "60", "rate": "18.00"},
        {"item": "Motor Housing Unit", "warehouse": "Main Warehouse",
         "quantity": "12", "rate": "66.00"},
    ]})
    return engine


def test_year_end_sheet_posts_gross_lines(stocked):
    engine = stocked
    planned = _run(engine, "plan_stock_count", {"warehouse": "Main Warehouse"})
    number = planned.data["number"]
    out = _run(engine, "record_count_sheet", {"plan": number, "lines": [
        {"item": "Circuit Board", "quantity": "38"},
        {"item": "Copper Wire", "quantity": "60"},
        {"item": "Motor Housing Unit", "quantity": "13"},
    ]})
    assert out.data["plan"] == number
    assert out.data["number"].startswith("SC-2026-")
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        qty, value = stock.on_hand(ctx, _item_id(ctx, conn, "Circuit Board"),
                                   _warehouse_id(ctx, conn, "Main Warehouse"))
        assert (qty, value) == (D(38), D("1140.00"))


def _item_id(ctx, conn, name: str) -> str:
    return conn.execute(select(m.item.c.id).where(
        m.item.c.company_id == ctx.company_id, m.item.c.name == name)).scalar_one()


def _warehouse_id(ctx, conn, name: str) -> str:
    from erpclaw_stock import tables as t

    return conn.execute(select(t.warehouse.c.id).where(
        t.warehouse.c.company_id == ctx.company_id, t.warehouse.c.name == name)).scalar_one()


def test_sheet_by_scan_warns_for_rest(stocked):
    engine = stocked
    _run(engine, "add_item", {"name": "Widget", "price": "20.00", "unit": "each",
                              "kind": "stock", "valuation_method": "fifo"})
    _run(engine, "add_barcode", {"code": "5901234123457", "type": "EAN-13",
                                 "item": "Widget"})
    _run(engine, "add_supplier", {"name": "Elm Bearing Foundry"})
    _run(engine, "record_goods_received", {"supplier": "Elm Bearing Foundry",
                                           "warehouse": "Main Warehouse",
                                           "settlement": "still_owed", "lines": [
                                               {"item": "Widget", "quantity": "50",
                                                "rate": "12.00"}]})
    planned = _run(engine, "plan_stock_count", {"warehouse": "Main Warehouse"})
    number = planned.data["number"]
    card = approvals.propose(engine, REGISTRY.contracts["record_count_sheet"],
                             {"plan": number, "lines": [
                                 {"scan": "5901234123457", "quantity": "48"}]})
    assert card.status == "card"
    assert ("3 lines not counted: Circuit Board, Copper Wire and Motor Housing Unit."
            in (card.card or {}).get("warnings", []))
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed"


def test_second_sheet_for_plan_is_refused(stocked):
    engine = stocked
    planned = _run(engine, "plan_stock_count", {"warehouse": "Main Warehouse"})
    number = planned.data["number"]
    _run(engine, "record_count_sheet", {"plan": number, "lines": [
        {"item": "Copper Wire", "quantity": "60"}]})
    with pytest.raises(Refusal) as caught:
        approvals.propose(engine, REGISTRY.contracts["record_count_sheet"],
                          {"plan": number, "lines": [
                              {"item": "Copper Wire", "quantity": "60"}]})
    assert caught.value.code == "count_already_entered"


def test_matching_sheet_closes_without_posting(stocked):
    engine = stocked
    planned = _run(engine, "plan_stock_count", {"warehouse": "Main Warehouse"})
    number = planned.data["number"]
    before = _ledger_count(engine)
    out = _run(engine, "record_count_sheet", {"plan": number, "lines": [
        {"item": "Circuit Board", "quantity": "40"},
        {"item": "Copper Wire", "quantity": "60"},
        {"item": "Motor Housing Unit", "quantity": "12"},
    ]})
    assert out.data["plan"] == number
    assert _ledger_count(engine) == before


def _ledger_count(engine) -> int:
    with engine.connect() as conn:
        return conn.execute(select(m.ledger_entry.c.id)).all().__len__()


def test_cancel_of_sheet_restores_books(stocked):
    engine = stocked
    planned = _run(engine, "plan_stock_count", {"warehouse": "Main Warehouse"})
    number = planned.data["number"]
    out = _run(engine, "record_count_sheet", {"plan": number, "lines": [
        {"item": "Circuit Board", "quantity": "38"}]})
    sheet = out.data["number"]
    _run(engine, "cancel_stock_movement", {"document": sheet, "date": TODAY})
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        qty, _ = stock.on_hand(ctx, _item_id(ctx, conn, "Circuit Board"),
                               _warehouse_id(ctx, conn, "Main Warehouse"))
        assert qty == D(40)

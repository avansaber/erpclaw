"""The supplier credits read lists credits dated on or before a date.

Each entry carries its number, supplier, date, total and what it took
off each payable item. A date before the credit gives no row, and a
supplier filter keeps other suppliers out.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.payable_tables import supplier_payable
from erpclaw_core.plugins import call_service

ORDER_DAY = "2026-11-01"
TODAY = "2026-11-15"
SUPPLIER = "City Power"
OTHER = "Elm Bearing Foundry"
ITEM = "Freight"


def _approve(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", ORDER_DAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _approve(eng, owner, "set_up_company", {
            "name": "Credits Read Co", "currency": "USD", "fiscal_year_start_month": 1,
            "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"})
        _approve(eng, owner, "add_supplier", {"name": SUPPLIER})
        _approve(eng, owner, "add_supplier", {"name": OTHER})
        _approve(eng, owner, "add_item", {
            "name": ITEM, "price": "100.00", "unit": "each", "kind": "service"})
        order = _approve(eng, owner, "create_purchase_order", {
            "supplier": SUPPLIER, "delivery_date": "2026-11-20",
            "lines": [{"item": ITEM, "quantity": "10", "rate": "100.00",
                       "account": "Electricity"}]})["data"]["number"]
        bill = _approve(eng, owner, "record_bill", {
            "supplier": SUPPLIER,
            "lines": [{"item": ITEM, "quantity": "10", "order": order}]})["data"]["number"]
        monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
        _approve(eng, owner, "record_supplier_credit", {
            "bill": bill, "lines": [{"item": ITEM, "quantity": "2"}],
            "date": "2026-11-10"})
        yield eng, owner, bill
    finally:
        drop_everything(eng)
        eng.dispose()


def _call(eng, args):
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        return call_service(ctx, "reports", "purchases.supplier_credits", args)


def _payable_id(eng, bill_number):
    with eng.connect() as conn:
        return conn.execute(select(supplier_payable.c.id).where(
            supplier_payable.c.source_type == "supplier_bill",
            supplier_payable.c.source_number == bill_number)).scalar_one()


def _supplier_id(eng, name):
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        return ctx.conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id,
            m.party.c.kind == "supplier",
            m.party.c.name == name)).scalar_one()


def test_the_read_lists_credits_dated_by_then(books):
    eng, _owner, bill = books
    assert _call(eng, {"as_of": "2026-11-05"})["credits"] == []
    out = _call(eng, {"as_of": "2026-11-10"})
    assert len(out["credits"]) == 1
    (entry,) = out["credits"]
    assert entry["total"] == "200.00"
    assert entry["taken"] == [{"payable_id": _payable_id(eng, bill), "amount": "200.00"}]
    assert _call(eng, {"as_of": "2026-11-10", "supplier_id": _supplier_id(eng, OTHER)})["credits"] == []

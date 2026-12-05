"""What a return refuses: invoiced quantities, more than delivered, twice, a service line, an unknown
delivery, and nothing left."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import func, select

from erpclaw_core import models as m
from erpclaw_sales import tables as t
from erpclaw_stock import tables as st

from sales_return_books import deliver, fresh, order, refused, returns

D = Decimal


def _state(b) -> tuple:
    with b.engine.connect() as conn:
        counts = tuple(conn.execute(select(func.count()).select_from(tbl).where(
            tbl.c.company_id == b.company)).scalar() for tbl in
            (t.order, t.delivery, t.return_, t.return_line, st.entry, m.posting))
    return (*counts, b.head("Copper Wire", "Main Warehouse"))


def test_returning_an_invoiced_delivery_is_refused_with_nothing_left(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    b = fresh(engine)
    number = order(b, qty="6")
    note = deliver(b, number)
    _, invoiced = b.run("create_invoice", customer="Hooli", order=number)
    assert invoiced.status == "committed", invoiced.text
    before = _state(b)
    got = refused(b, "record_sales_return", {"delivery": note, "items": [{"item": "Copper Wire", "quantity": "2"}]})
    assert got.code == "return_exceeds_uninvoiced", got.message
    assert got.data == {"left": "0"}, got.data
    assert "0" in got.message and "Copper Wire" in got.message and note in got.message
    assert _state(b) == before
    got = refused(b, "record_sales_return", {"delivery": note, "everything": True})
    assert got.code == "nothing_to_return", got.message
    assert _state(b) == before


def test_returning_more_than_delivered_names_what_is_left(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    b = fresh(engine)
    number = order(b, qty="6")
    note = deliver(b, number, "Copper Wire", "2")
    before = _state(b)
    got = refused(b, "record_sales_return", {"delivery": note, "items": [{"item": "Copper Wire", "quantity": "3"}]})
    assert got.code == "return_exceeds_uninvoiced", got.message
    assert got.data == {"left": "2"}, got.data
    assert "2" in got.message
    assert _state(b) == before


def test_a_second_return_of_the_same_goods_is_refused(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    b = fresh(engine)
    number = order(b, qty="4")
    note = deliver(b, number)
    _, first = returns(b, note, "Copper Wire", "3")
    assert first.data["total"] == "54.00", first.text
    before = _state(b)
    got = refused(b, "record_sales_return", {"delivery": note, "items": [{"item": "Copper Wire", "quantity": "2"}]})
    assert got.code == "return_exceeds_uninvoiced", got.message
    assert got.data == {"left": "1"}, got.data
    assert _state(b) == before
    _, second = returns(b, note, "Copper Wire", "1")
    assert second.data == {"number": "SR-2026-00002", "total": "18.00"}, second.text


def test_a_service_delivery_has_nothing_to_take_back(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    b = fresh(engine)
    _, made = b.run("add_item", name="Consulting", price="150.00", unit="hour", kind="service")
    assert made.status == "committed", made.text
    number = order(b, item="Consulting", qty="2")
    note = deliver(b, number)
    before = _state(b)
    got = refused(b, "record_sales_return", {"delivery": note, "items": [{"item": "Consulting", "quantity": "1"}]})
    assert got.code == "delivery_not_stock", got.message
    assert "Consulting" in got.message and note in got.message
    assert _state(b) == before
    got = refused(b, "record_sales_return", {"delivery": note, "everything": True})
    assert got.code == "nothing_to_return", got.message


def test_unknown_delivery_and_unknown_item(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    b = fresh(engine)
    number = order(b, qty="2")
    note = deliver(b, number)
    got = refused(b, "record_sales_return",
                  {"delivery": "DN-2026-00999", "items": [{"item": "Copper Wire", "quantity": "1"}]})
    assert got.code == "delivery_unknown", got.message
    got = refused(b, "record_sales_return",
                  {"delivery": note, "items": [{"item": "Circuit Board", "quantity": "1"}]})
    assert got.code == "item_not_on_delivery", got.message
    assert "Circuit Board" in got.message and note in got.message

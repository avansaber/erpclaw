"""The undelivered-lines read service: part and full delivery, a cancelled order, an unknown id, the call
from another plugin through the service boundary, and the proof that it writes nothing."""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import func, select

from erpclaw_core import models as m
from erpclaw_core.common import Refusal, new_id
from erpclaw_core.plugins import REGISTRY, call_service
from erpclaw_sales import tables as t
from erpclaw_sales.undelivered import UndeliveredLinesIn, undelivered_lines

from service_plugins import install
from undelivered_books import cancel, deliver, order, order_id, stocked
from undelivered_caller import CALLER, caller_plugin


def _read(b, oid: str) -> dict:
    with b.engine.connect() as conn:
        return undelivered_lines(b.ctx(conn), UndeliveredLinesIn(order=oid))


def test_part_delivered_order_shows_what_is_left(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    b.item("Cable Tie", "2.00")
    b.receive("Cable Tie", "Main Warehouse", "50", "1.00", date(2026, 1, 1))
    number = order(b, items=[{"item": "Copper Wire", "quantity": "10"},
                             {"item": "Cable Tie", "quantity": "4"}])
    deliver(b, number, 4, "Copper Wire")
    out = _read(b, order_id(b, number))
    assert out["number"] == number, out
    assert out["status"] == "partly_delivered", out
    assert [(ln["line"], ln["item"], ln["ordered"], ln["delivered"], ln["undelivered"]) for ln in out["lines"]] == [
        (1, "Copper Wire", "10", "4", "6"), (2, "Cable Tie", "4", "0", "4")], out
    for ln in out["lines"]:
        assert ln["line_id"] and ln["item_id"], out
    with b.engine.connect() as conn:
        rows = {r["line_no"]: r for r in conn.execute(select(t.order_line).where(
            t.order_line.c.company_id == b.company,
            t.order_line.c.order_id == order_id(b, number))).mappings()}
    assert [(ln["line_id"], ln["item_id"]) for ln in out["lines"]] == [
        (rows[1]["id"], rows[1]["item_id"]), (rows[2]["id"], rows[2]["item_id"])], out


def test_fully_delivered_order_shows_none_left(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    number = order(b, qty=6)
    deliver(b, number)
    out = _read(b, order_id(b, number))
    assert out["number"] == number, out
    assert out["status"] == "delivered", out
    assert [(ln["ordered"], ln["delivered"], ln["undelivered"]) for ln in out["lines"]] == [("6", "6", "0")], out


def test_cancelled_order_answers_its_lines_with_nothing_left(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    number = order(b, qty=6)
    cancel(b, number)
    out = _read(b, order_id(b, number))
    assert out["number"] == number, out
    assert out["status"] == "cancelled", out
    assert [(ln["ordered"], ln["delivered"], ln["undelivered"]) for ln in out["lines"]] == [("6", "0", "0")], out


def test_an_unknown_id_is_refused(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    number = order(b, qty=6)
    missing = new_id()
    assert missing != order_id(b, number)
    with b.engine.connect() as conn:
        with pytest.raises(Refusal) as caught:
            undelivered_lines(b.ctx(conn), UndeliveredLinesIn(order=missing))
    assert caught.value.code == "order_unknown"


def test_called_from_another_plugin_through_the_service(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    number = order(b, qty=10)
    deliver(b, number, 4)
    oid = order_id(b, number)
    install(monkeypatch, engine, caller_plugin())
    assert REGISTRY.services["sales.undelivered_lines"].effect == "read"
    with engine.connect() as conn:
        got = call_service(b.ctx(conn), CALLER, "sales.undelivered_lines", {"order": oid})
    assert got == _read(b, oid), got
    assert got["number"] == number and got["status"] == "partly_delivered", got
    assert [(ln["ordered"], ln["delivered"], ln["undelivered"]) for ln in got["lines"]] == [("10", "4", "6")], got


def _counts(b) -> dict:
    with b.engine.connect() as conn:
        return {
            name: conn.execute(select(func.count()).select_from(tbl).where(
                tbl.c.company_id == b.company)).scalar()
            for name, tbl in (("order", t.order), ("order_line", t.order_line),
                              ("delivery", t.delivery), ("delivery_line", t.delivery_line),
                              ("posting", m.posting), ("audit", m.audit_log))}


def test_the_read_writes_nothing(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    number = order(b, qty=10)
    deliver(b, number, 4)
    oid = order_id(b, number)
    before = _counts(b)
    first = _read(b, oid)
    second = _read(b, oid)
    assert first == second
    assert _counts(b) == before

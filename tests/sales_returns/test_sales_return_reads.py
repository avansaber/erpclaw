"""Reads after a return: the undelivered lines, the order list, and the delivery note's returned
quantities."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core.common import company_ctx
from erpclaw_sales import tables as t
from erpclaw_sales.order_list import LIST_CONTRACT, ListSalesOrders
from erpclaw_sales.undelivered import UndeliveredLinesIn, undelivered_lines
from erpclaw_sales_documents.order_documents import DeliveryNoteDocument, get_delivery_note_document

from sales_return_books import deliver, fresh, order, returns

D = Decimal


def _listed(b, **fields):
    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company, business_date=date(2026, 11, 15))
        return LIST_CONTRACT.run(ctx, ListSalesOrders(**fields))


def _undelivered(b, number: str) -> dict:
    with b.engine.connect() as conn:
        oid = conn.execute(select(t.order.c.id).where(
            t.order.c.company_id == b.company, t.order.c.number == number)).scalar_one()
        return undelivered_lines(company_ctx(conn, company_id=b.company), UndeliveredLinesIn(order=oid))


def _note(b, delivery: str, **fields):
    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company, business_date=date(2026, 11, 15))
        return get_delivery_note_document(ctx, DeliveryNoteDocument(delivery=delivery, **fields))


def test_undelivered_and_list_follow_a_return(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    b = fresh(engine)
    number = order(b, qty="6")
    note = deliver(b, number)
    _, back = returns(b, note, "Copper Wire", "2")
    assert back.data["total"] == "36.00", back.text
    got = _undelivered(b, number)
    assert got["number"] == number and got["status"] == "partly_delivered", got
    assert [(ln["ordered"], ln["delivered"], ln["undelivered"]) for ln in got["lines"]] == [("6", "4", "2")], got
    listed = _listed(b, customer="Hooli")
    assert listed.data["rows"][0]["lines"][0]["delivered"] == "4", listed.text
    assert listed.data["rows"][0]["lines"][0]["due"] == "2", listed.text


def test_delivery_note_shows_returned_quantities(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    b = fresh(engine)
    number = order(b, qty="6")
    note = deliver(b, number)
    out = _note(b, note)
    assert out.data["lines"] == [{"line": 1, "item": "Copper Wire", "quantity": "6"}], out.text
    assert "returned" not in out.text
    _, back = returns(b, note, "Copper Wire", "2")
    assert back.status == "committed", back.text
    out = _note(b, note)
    assert out.data["lines"] == [{"line": 1, "item": "Copper Wire", "quantity": "6", "returned": "2"}], out.text
    assert "(2 returned)" in out.text, out.text
    assert ("returned", "line 1", "2") in [(a.what, a.of, a.value) for a in out.amounts], out.amounts
    html = _note(b, note, format="html")
    assert "Returned" in html.data["html"] and ">2<" in html.data["html"]

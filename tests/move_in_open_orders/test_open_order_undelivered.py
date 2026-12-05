"""The undelivered lines of an order brought in with goods delivered before the move: the pre-move quantity
counts as delivered, and what ships after the move adds to it."""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_sales import tables as t
from erpclaw_sales.undelivered import UndeliveredLinesIn, undelivered_lines

from open_order_books import ACTION, books, deliver, open_order, run  # noqa: F401


def _lines(b, number: str) -> tuple[str, list[tuple]]:
    with b.engine.connect() as conn:
        oid = conn.execute(select(t.order.c.id).where(
            t.order.c.company_id == b.company, t.order.c.number == number)).scalar_one()
        out = undelivered_lines(b.ctx(conn), UndeliveredLinesIn(order=oid))
    return out["status"], [(ln["line"], ln["item"], ln["ordered"], ln["delivered"], ln["undelivered"])
                           for ln in out["lines"]]


def test_pre_move_quantities_count_as_delivered(books):
    b = books
    run(b, ACTION, open_order("Initech", [
        {"item": "Circuit Board", "quantity": "8", "delivered_before_move": "3"},
        {"item": "Copper Wire", "quantity": "5"}], "OLD-801"))
    assert _lines(b, "SO-2026-00001") == ("partly_delivered", [
        (1, "Circuit Board", "8", "3", "5"), (2, "Copper Wire", "5", "0", "5")])
    deliver(b, "SO-2026-00001", "Circuit Board", "5")
    assert _lines(b, "SO-2026-00001") == ("partly_delivered", [
        (1, "Circuit Board", "8", "8", "0"), (2, "Copper Wire", "5", "0", "5")])


def test_an_order_delivered_in_full_before_the_move_has_nothing_undelivered(books):
    b = books
    run(b, ACTION, open_order("Hooli", [{"item": "Copper Wire", "quantity": "6", "delivered_before_move": "6"}],
                              "OLD-802"))
    assert _lines(b, "SO-2026-00001") == ("delivered", [(1, "Copper Wire", "6", "6", "0")])

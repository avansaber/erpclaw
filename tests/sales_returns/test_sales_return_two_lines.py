"""An item on two lines of one delivery: a return takes the oldest line first, then the next, and refuses more
than both lines still hold."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_sales import tables as t

from sales_return_books import fresh, refused, returns

D = Decimal


def test_a_return_spreads_over_the_item_lines_of_one_delivery(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    b = fresh(engine)
    _, made = b.run("create_sales_order", customer="Hooli",
                    items=[{"item": "Copper Wire", "quantity": "3"}, {"item": "Circuit Board", "quantity": "1"},
                           {"item": "Copper Wire", "quantity": "2"}],
                    delivery_date="2026-11-16")
    assert made.status == "committed", made.text
    _, note = b.run("deliver_order", order=made.data["number"])
    assert note.status == "committed", note.text
    card, out = returns(b, note.data["number"], "Copper Wire", "4")
    assert out.data == {"number": "SR-2026-00001", "total": "72.00"}, out.text
    with b.engine.connect() as conn:
        rows = conn.execute(select(t.return_line.c.line_no, t.return_line.c.qty, t.return_line.c.cost).join(
            t.return_, t.return_.c.id == t.return_line.c.return_id).where(
            t.return_.c.company_id == b.company).order_by(t.return_line.c.line_no)).all()
    assert [(n, D(q), D(c)) for n, q, c in rows] == [(1, D("3"), D("54.00")), (2, D("1"), D("18.00"))]
    got = refused(b, "record_sales_return",
                  {"delivery": note.data["number"], "items": [{"item": "Copper Wire", "quantity": "2"}]})
    assert got.code == "return_exceeds_uninvoiced", got.message
    assert got.data == {"left": "1"}, got.data
    _, rest = returns(b, note.data["number"], everything=True)
    assert rest.data == {"number": "SR-2026-00002", "total": "48.00"}, rest.text
    b.verify()

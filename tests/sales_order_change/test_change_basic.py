"""A change adds a line and moves the date; the old revision stays readable."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import text

from erpclaw_core.approvals import approve

import pytest

from change_books import Books, ensure_registered

D = Decimal


@pytest.fixture(autouse=True)
def _registered(monkeypatch):
    ensure_registered(monkeypatch)


def _lines(b: Books, number: str) -> list[dict]:
    with b.engine.connect() as conn:
        order_id = conn.execute(text("SELECT id FROM sales_order WHERE company_id = :c AND number = :n"),
                                {"c": b.company, "n": number}).scalar_one()
        return [dict(r) for r in conn.execute(text(
            "SELECT line_no, item_id, quantity, rate, amount, revision FROM sales_order_line"
            " WHERE company_id = :c AND order_id = :o ORDER BY revision, line_no"),
            {"c": b.company, "o": order_id}).mappings().all()]


def _dated(row) -> dict:
    return {k: date.fromisoformat(v) if k.endswith("_date") and isinstance(v, str) else v
            for k, v in row.items()}


def _order(b: Books, number: str) -> dict:
    with b.engine.connect() as conn:
        return _dated(dict(conn.execute(text(
            "SELECT number, revision, delivery_date, total FROM sales_order"
            " WHERE company_id = :c AND number = :n"), {"c": b.company, "n": number}).mappings().one()))


def _revisions(b: Books, number: str) -> list[dict]:
    with b.engine.connect() as conn:
        order_id = conn.execute(text("SELECT id FROM sales_order WHERE company_id = :c AND number = :n"),
                                {"c": b.company, "n": number}).scalar_one()
        return [_dated(dict(r)) for r in conn.execute(text(
            "SELECT revision, delivery_date, total, operation_key FROM sales_order_revision"
            " WHERE order_id = :o ORDER BY revision"), {"o": order_id}).mappings().all()]


def _names(b: Books) -> dict[str, str]:
    with b.engine.connect() as conn:
        rows = conn.execute(text("SELECT id, name FROM item WHERE company_id = :c"),
                            {"c": b.company}).mappings().all()
        return {r["id"]: r["name"] for r in rows}


def test_add_a_line_and_move_the_date(engine):
    b = Books(engine)
    b.customer("Initech")
    b.item("Circuit Board", "45.00")
    b.item("Copper Wire", "28.00")
    _, so = b.run("create_sales_order", customer="Initech",
                  items=[{"item": "Circuit Board", "quantity": 2}], delivery_date="2026-11-22")
    assert so.status == "committed", so.text
    number = so.data["number"]
    assert so.data["total"] == "90.00"
    card, out = b.run("change_sales_order", order=number,
                      items=[{"item": "Circuit Board", "quantity": 2},
                             {"item": "Copper Wire", "quantity": 1}],
                      delivery_date="2026-11-25")
    assert out.status == "committed", out.text
    assert out.data == {"number": number, "total": "118.00", "revision": 2}
    assert "revision 2" in out.text and "118.00 USD" in out.text and "25 Nov 2026" in out.text
    order = _order(b, number)
    assert (order["revision"], str(order["total"])) == (2, "118.00")
    assert order["delivery_date"] == date(2026, 11, 25)
    lines = _lines(b, number)
    assert [(r["revision"], r["line_no"]) for r in lines] == [(1, 1), (2, 1), (2, 2)]
    names = _names(b)
    live = [r for r in lines if r["revision"] == 2]
    assert [(names[r["item_id"]], r["quantity"], r["rate"], r["amount"]) for r in live] == [
        ("Circuit Board", "2", "45.00", "90.00"), ("Copper Wire", "1", "28.00", "28.00")]
    old = [r for r in lines if r["revision"] == 1]
    assert [(names[r["item_id"]], r["quantity"]) for r in old] == [("Circuit Board", "2")]
    kept = _revisions(b, number)
    assert len(kept) == 1
    assert (kept[0]["revision"], str(kept[0]["total"])) == (1, "90.00")
    assert kept[0]["delivery_date"] == date(2026, 11, 22)
    assert kept[0]["operation_key"] == card.operation_key


def test_a_restated_list_that_drops_a_line_warns(engine):
    b = Books(engine)
    b.customer("Initech")
    b.item("Circuit Board", "45.00")
    b.item("Copper Wire", "28.00")
    _, so = b.run("create_sales_order", customer="Initech",
                  items=[{"item": "Circuit Board", "quantity": 2},
                         {"item": "Copper Wire", "quantity": 2}], delivery_date="2026-11-22")
    number = so.data["number"]
    card = b.propose("change_sales_order", order=number,
                     items=[{"item": "Circuit Board", "quantity": 2}])
    assert card.status == "card", card.text
    warnings = card.card.get("warnings", [])
    assert any("Copper Wire" in w and "2" in w and "leaves the order" in w for w in warnings), warnings
    out = approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    assert out.data["total"] == "90.00" and out.data["revision"] == 2


def test_a_kept_item_keeps_its_rate_after_a_price_move(engine):
    b = Books(engine)
    b.customer("Initech")
    b.item("Circuit Board", "45.00")
    b.item("Copper Wire", "28.00")
    _, so = b.run("create_sales_order", customer="Initech",
                  items=[{"item": "Circuit Board", "quantity": 2}], delivery_date="2026-11-22")
    number = so.data["number"]
    with b.engine.begin() as conn:
        conn.execute(text("UPDATE item SET standard_rate = '50.00'"
                           " WHERE company_id = :c AND name = 'Circuit Board'"), {"c": b.company})
    _, out = b.run("change_sales_order", order=number,
                   items=[{"item": "Circuit Board", "quantity": 2},
                          {"item": "Copper Wire", "quantity": 1}],
                   delivery_date="2026-11-25")
    assert out.status == "committed", out.text
    assert out.data["total"] == "118.00"
    lines = _lines(b, number)
    names = _names(b)
    live = [r for r in lines if r["revision"] == 2]
    assert [(names[r["item_id"]], r["rate"]) for r in live] == [
        ("Circuit Board", "45.00"), ("Copper Wire", "28.00")]

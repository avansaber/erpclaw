"""The open order reads behind stock planning: no statement carries more parameters when the books hold more.

Open sales orders with their deliveries, open purchase order lines and reorder levels are added; the largest
number of parameters any one statement of a read carries stays as it was.
"""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import event, select

from erpclaw_core.common import company_ctx, now
from erpclaw_core.plugins import call_service
from erpclaw_purchases import order_tables as ot
from erpclaw_purchases import reorder, reorder_orders
from erpclaw_purchases import reorder_tables as rt
from erpclaw_sales import stock_sales as ss
from erpclaw_sales import tables as t

from reorder_books import DAY, fresh, set_level, supplier

SUPPLIER = "Elm Bearing Foundry"


def _largest(engine, read) -> int:
    """The most parameters any one statement of the read carries."""
    seen: list[int] = []

    def note(conn, cursor, statement, parameters, context, executemany):
        seen.append(len(parameters or ()))

    event.listen(engine, "before_cursor_execute", note)
    try:
        read()
    finally:
        event.remove(engine, "before_cursor_execute", note)
    return max(seen)


def _read(b, fn):
    with b.engine.connect() as conn:
        return fn(company_ctx(conn, company_id=b.company, business_date=DAY))


def _wanted(b, item: str) -> None:
    """A level above the stock, so the item has a proposal, and an open purchase order and delivered sales order
    of it."""
    set_level(b, item=item, level="500", quantity="10", supplier=SUPPLIER)
    for contract, fields in (
            ("create_purchase_order", {"supplier": SUPPLIER, "delivery_date": "2026-11-20",
                                       "lines": [{"item": item, "quantity": "2", "rate": "3.00"}]}),
            ("create_sales_order", {"customer": "Acme Corporation", "delivery_date": "2026-11-20",
                                    "items": [{"item": item, "quantity": "2"}]})):
        _, out = b.run(contract, **fields)
        assert out.status == "committed", out.text
        if contract == "create_sales_order":
            _, done = b.run("deliver_order", order=out.data["number"])
            assert done.status == "committed", done.text


READS = {
    "open_order_lines": lambda b: _read(b, lambda ctx: call_service(
        ctx, "manufacturing", "sales.open_order_lines", {})),
    "reorder_proposals": lambda b: _read(b, lambda ctx: reorder.reorder_proposals(ctx, as_of=ctx.today)),
    "proposal_orders": lambda b: _read(b, lambda ctx: reorder_orders.plan_proposal_orders(
        ctx, reorder_orders.OrderFromProposals(delivery_date=date(2026, 11, 20)))),
}


def test_the_open_order_reads_do_not_grow_with_the_books(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY.isoformat())
    b = fresh(engine)
    _wanted(b, "Widget")
    few = {name: _largest(b.engine, lambda: read(b)) for name, read in READS.items()}
    for k in range(14):
        b.item(f"Part {k:02d}", "5.00")
        b.receive(f"Part {k:02d}", "Main Warehouse", "10", "2.00", DAY)
        _wanted(b, f"Part {k:02d}")
    many = {name: _largest(b.engine, lambda: read(b)) for name, read in READS.items()}
    assert many == few
    proposals = READS["reorder_proposals"](b)
    assert len(proposals) == 16 - 1  # every wanted item, and not Gizmo, which has no level
    for row in proposals:  # each one read its own open order line
        assert [table for table, _ in row["read_set"]].count("purchase_order_line") == 1, row["item"]


def _did(b, contract: str, **fields) -> str:
    _, out = b.run(contract, **fields)
    assert out.status == "committed", (contract, out.text)
    return out.data.get("number")


def test_the_open_order_reads_name_the_same_rows(engine, monkeypatch):
    """A part receipt with a return to the supplier, and a part delivery with a sales return: each read names
    exactly those rows."""
    monkeypatch.setenv("ERPCLAW_TODAY", DAY.isoformat())
    b = fresh(engine)
    set_level(b, item="Widget", level="500", quantity="10", supplier=SUPPLIER)
    order = _did(b, "create_purchase_order", supplier=SUPPLIER, delivery_date="2026-11-20",
                 lines=[{"item": "Widget", "quantity": "8", "rate": "3.00"}])
    receipt = _did(b, "receive_purchase_order", order=order, lines=[{"item": "Widget", "received": "5"}])
    _did(b, "return_to_supplier", receipt=receipt, lines=[{"item": "Widget", "quantity": "1", "reason": "bent"}])
    sold = _did(b, "create_sales_order", customer="Acme Corporation", delivery_date="2026-11-20",
                items=[{"item": "Widget", "quantity": "6"}])
    note = _did(b, "deliver_order", order=sold, items=[{"item": "Widget", "quantity": "4"}])
    _did(b, "record_sales_return", delivery=note, items=[{"item": "Widget", "quantity": "1"}])

    with b.engine.connect() as conn:
        def all_of(table):
            return {(table.name, row) for row in conn.execute(select(table.c.id)).scalars()}

        bought = set().union(*(all_of(table) for table in (
            ot.purchase_order, ot.purchase_order_line, ot.purchase_receipt, ot.purchase_receipt_line,
            ot.purchase_return_line)))
        returned = all_of(t.return_line)
        delivered = all_of(t.delivery_line)
    assert len(bought) == 5 and len(returned) == 1 and len(delivered) == 1
    [proposal] = READS["reorder_proposals"](b)
    assert {(table, row) for table, row in proposal["read_set"] if table.startswith("purchase_")
            and table != "purchase_reorder_level"} == bought
    lines = READS["open_order_lines"](b)
    named = {(table, row) for table, row in lines["read_set"]}
    assert returned <= named and delivered <= named
    assert [(row["item"], row["due"]) for row in lines["lines"]] == [("Widget", "3")]


def test_an_order_cancelled_while_open_order_lines_run_still_gets_an_answer(engine, monkeypatch):
    """Each statement sees what was committed before it, so an order can stop being open after its lines were read
    and before their items are. The read answers the lines it took, with their items."""
    monkeypatch.setenv("ERPCLAW_TODAY", DAY.isoformat())
    b = fresh(engine)
    sold = _did(b, "create_sales_order", customer="Acme Corporation", delivery_date="2026-11-20",
                items=[{"item": "Widget", "quantity": "6"}])  # no other open order has the item
    order_state = ss.order_state

    def cancelled_after_the_lines(ctx, head):
        state = order_state(ctx, head)
        ctx.conn.execute(t.order.update().where(
            t.order.c.company_id == ctx.company_id, t.order.c.id == head["id"]).values(status="cancelled", cancelled_at=now()))
        return state

    monkeypatch.setattr(ss, "order_state", cancelled_after_the_lines)
    lines = READS["open_order_lines"](b)
    assert [(row["number"], row["item"], row["due"]) for row in lines["lines"]] == [(sold, "Widget", "6")]


@pytest.mark.postgres_only("database triggers")
def test_a_level_given_another_supplier_while_proposals_run_still_names_its_supplier(engine, monkeypatch):
    """Each statement sees what was committed before it, so a level can get another supplier after the levels were
    read and before the suppliers' names are. The read names the suppliers of the levels it took. The database
    refuses to change a level, so the test lifts that rule in the read's own transaction, which is not committed."""
    monkeypatch.setenv("ERPCLAW_TODAY", DAY.isoformat())
    b = fresh(engine)
    other = supplier(b, "Oak Tool Works")
    set_level(b, item="Widget", level="500", quantity="10", supplier=SUPPLIER)  # no other level names them
    set_level(b, item="Gizmo", level="500", quantity="10", supplier="Oak Tool Works")
    warehouses = reorder._lookup_warehouses
    level = rt.purchase_reorder_level

    def changed_after_the_levels(ctx):
        ctx.conn.exec_driver_sql("ALTER TABLE purchase_reorder_level DISABLE TRIGGER USER")
        ctx.conn.execute(level.update().where(
            level.c.company_id == ctx.company_id, level.c.item_id == b.ids["Widget"]).values(supplier_id=other))
        return warehouses(ctx)

    monkeypatch.setattr(reorder, "_lookup_warehouses", changed_after_the_levels)
    named = [(row["item"], row["supplier"]) for row in READS["reorder_proposals"](b)]
    assert named == [("Gizmo", "Oak Tool Works"), ("Widget", SUPPLIER)]
    plan = READS["proposal_orders"](b)
    assert [order.plan.supplier["name"] for order in plan.orders] == [SUPPLIER, "Oak Tool Works"]

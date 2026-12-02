"""A store request's quantities are numbers: an ask for 10 is more than an ask for 9, so 9 sent of 10 leaves 1 open
and the request open. Read as text, "10" would sort before "9"."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select, text

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id, now
from erpclaw_core.plugins import REGISTRY
from erpclaw_stock import service as stock
from erpclaw_stock import stock_requests as req
from erpclaw_stock import tables as t
from erpclaw_stock.service import Trusted

WIRE, HOUSING = "Copper Wire", "Motor Housing Unit"


@pytest.fixture
def stores(engine) -> dict[str, str]:
    """Two warehouses and two stock items in the demo books: their ids by name."""
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        if not stock.warehouses(ctx):
            stock.create_warehouse(ctx, "Main Warehouse", default=True)
        stock.create_warehouse(ctx, "Leeds")
        ids = {name: item_id for name, item_id in conn.execute(select(m.item.c.name, m.item.c.id).where(
            m.item.c.company_id == ctx.company_id, m.item.c.name.in_((WIRE, HOUSING))))}
        for item_id in ids.values():
            stock.make_stock_item(ctx, item_id, "moving_average")
    return ids


def _ask(engine) -> str:
    """Leeds asks Main Warehouse for 9 of the first item and 10 of the second, through the real card."""
    card = approvals.propose(engine, REGISTRY.contracts["request_stock"], {
        "source": "Main Warehouse", "target": "Leeds",
        "lines": [{"item": WIRE, "quantity": "9"}, {"item": HOUSING, "quantity": "10"}]})
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    return out.data["number"]


def _send(engine, number: str, item_id: str, qty: str, voucher_number: str) -> None:
    """Goods sent against the request: a move voucher that names it, and the goods coming in at the asking warehouse
    through the stock service's trusted receipt, which is what the request counts as sent."""
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        request = req.find_request(ctx, number)
        voucher_id = new_id()
        conn.execute(t.voucher.insert().values(
            id=voucher_id, company_id=ctx.company_id, kind="move", number=voucher_number, posting_date=ctx.today,
            created_at=now()))
        conn.execute(t.move.insert().values(
            id=new_id(), company_id=ctx.company_id, voucher_id=voucher_id,
            source_warehouse_id=request["source_warehouse_id"], target_warehouse_id=request["target_warehouse_id"],
            request_id=request["id"]))
        trusted = Trusted("goods sent against a store request, in its quantity test")
        stock.receive(ctx, voucher_id, item_id, request["target_warehouse_id"], qty, "5", ctx.today, trusted=trusted)
        trusted.verify(ctx)


def _open(engine, number: str) -> dict[str, Decimal]:
    with engine.connect() as conn:
        return req.open_quantities(company_ctx(conn), number)


def _status(engine, number: str) -> str:
    with engine.connect() as conn:
        return req.run_get_request(company_ctx(conn), req.GetStockRequest(request=number)).data["status"]


def test_a_quantity_reads_back_as_a_decimal(engine, stores):
    number = _ask(engine)
    with engine.connect() as conn:
        request = req.find_request(company_ctx(conn), number)
        rows = conn.execute(select(t.request_line.c.item_id, t.request_line.c.qty).where(
            t.request_line.c.request_id == request["id"]).order_by(t.request_line.c.line_no)).all()
        stored = conn.execute(text("SELECT qty FROM stock_request_line WHERE request_id = :r ORDER BY line_no"),
                              {"r": request["id"]}).scalars().all()
    assert [type(qty) for _, qty in rows] == [Decimal, Decimal]
    assert [(item_id, qty) for item_id, qty in rows] == [(stores[WIRE], Decimal(9)), (stores[HOUSING], Decimal(10))]
    assert max(qty for _, qty in rows) == Decimal(10)
    assert stored == ["9", "10"] and max(stored) == "9", "the stored text alone orders 10 before 9"


def test_open_quantities_and_the_filled_check_follow_the_numbers(engine, stores):
    number = _ask(engine)
    wire, housing = stores[WIRE], stores[HOUSING]

    before = _open(engine, number)
    assert before == {wire: Decimal(9), housing: Decimal(10)}
    assert all(type(qty) is Decimal for qty in before.values())
    assert _status(engine, number) == "open"

    _send(engine, number, housing, "9", "MOVE-1")
    assert _open(engine, number) == {wire: Decimal(9), housing: Decimal(1)}
    assert _status(engine, number) == "open", "9 sent of 10 asked does not fill the line"

    _send(engine, number, wire, "9", "MOVE-2")
    assert _open(engine, number) == {wire: Decimal(0), housing: Decimal(1)}
    assert _status(engine, number) == "open", "one line filled is not the request filled"

    _send(engine, number, housing, "1", "MOVE-3")
    assert _open(engine, number) == {wire: Decimal(0), housing: Decimal(0)}
    assert _status(engine, number) == "filled"

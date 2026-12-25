"""A bill that names its goods receipt takes over the
receipt's payable.

Goods received with
settlement still_owed opens a supplier payable at once, and a bill for the
same goods opened a second payable. Nothing linked the two.

The first test shows the closed fault: goods received 300.00 still owed,
then a bill of 300.00 naming the receipt gives one payable of 300.00, and
the bill's own posting has no payable line for it.

The second test shows the migration's guard: the database guard on
supplier_payable accepts exactly the takeover (the source of an open goods
receipt item moves to the bill that names it, once, with the same amounts
and supplier) and still refuses every other repoint.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.payable_tables import supplier_payable
from erpclaw_stock import service as stock

SUPPLIER = "Copperline Metals"
ITEM = "Copper Rod"
GR_DATE = "2026-10-20"
BILL_DATE = "2026-10-21"


def _company(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(select(m.company.c.id)).scalar_one()


def _warehouse(engine, cid) -> None:
    with engine.begin() as conn:
        stock.create_warehouse(company_ctx(conn, company_id=cid), "Main Warehouse", None, default=True)


def _stock_item(engine, cid) -> None:
    with engine.begin() as conn:
        iid = new_id()
        conn.execute(m.item.insert().values(id=iid, company_id=cid, name=ITEM,
                                            unit="unit", standard_rate="10.00"))
        stock.make_stock_item(company_ctx(conn, company_id=cid), iid, "moving_average", None)


def _supplier(engine, cid) -> None:
    with engine.begin() as conn:
        conn.execute(m.party.insert().values(id=new_id(), company_id=cid, kind="supplier",
                                             name=SUPPLIER))


def _setup(engine):
    cid = _company(engine)
    _warehouse(engine, cid)
    _stock_item(engine, cid)
    _supplier(engine, cid)
    return cid


def _receive(engine, owner) -> str:
    card = door.act(engine, "record_goods_received", {
        "supplier": SUPPLIER,
        "lines": [{"item": ITEM, "quantity": "30", "rate": "10.00"}],
        "date": GR_DATE, "settlement": "still_owed"}, owner)
    assert card["kind"] == "card", card
    received = door.approve(engine, card["card_id"], card["digest"], owner)
    assert received["kind"] == "posted", received
    return received["data"]["number"]


def _receive_and_bill(engine, owner):
    _setup(engine)
    gr_number = _receive(engine, owner)
    card = door.act(engine, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "300.00"}],
        "date": BILL_DATE, "goods_received": gr_number}, owner)
    assert card["kind"] == "card", card
    return gr_number, card


def _open_payables(engine, cid):
    with engine.connect() as conn:
        supplier_id = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == cid, m.party.c.name == SUPPLIER)).scalar_one()
        return [dict(r) for r in conn.execute(select(supplier_payable).where(
            supplier_payable.c.company_id == cid,
            supplier_payable.c.supplier_id == supplier_id,
            supplier_payable.c.status == "open")).mappings()]


def test_f7_bill_for_received_goods_opens_a_second_payable(engine):
    """Goods received 300.00 still owed, then a bill of 300.00 naming the
    receipt: one payable of 300.00, the bill's own posting has no payable
    line for it, and payables says 300.00."""
    owner = door.person(engine)
    gr_number, card = _receive_and_bill(engine, owner)
    assert card["warnings"] == ["This bill cannot be cancelled later. Compare it with the supplier's paper first."]
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["ledger"] == []
    rows = _open_payables(engine, _company(engine))
    assert len(rows) == 1
    assert rows[0]["source_type"] == "stock_goods_received"
    assert rows[0]["source_number"] == posted["data"]["number"]
    assert rows[0]["outstanding"] == Decimal("300.00")
    read = door.act(engine, "get_metric", {"metric": "payables"}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["value"] == "300.00"


@pytest.mark.postgres_only("database triggers")
def test_goods_receipt_payable_cannot_be_repointed_to_a_bill(engine):
    """The guard accepts exactly the takeover and still refuses every other
    repoint: a taken-over item cannot move again, no amount moves beside a
    repoint, and the number moves only from a receipt to a bill."""
    owner = door.person(engine)
    gr_number, card = _receive_and_bill(engine, owner)
    bill_number = door.approve(engine, card["card_id"], card["digest"], owner)["data"]["number"]
    other_gr = _receive(engine, owner)
    cid = _company(engine)
    rows = _open_payables(engine, cid)
    taken = next(r for r in rows if r["source_number"] == bill_number)
    receipt = next(r for r in rows if r["source_number"] == other_gr)
    assert taken["source_type"] == "stock_goods_received"
    assert receipt["source_type"] == "stock_goods_received"
    refused = [
        # the taken-over item cannot be pointed back at the receipt
        (taken["id"], {"source_number": gr_number}),
        # nor given another bill's number
        (taken["id"], {"source_number": "BILL-2026-00009"}),
        # no amount moves with or without a repoint
        (taken["id"], {"amount": Decimal("999.00")}),
        (receipt["id"], {"source_number": "BILL-2026-00001", "outstanding": Decimal("100.00")}),
        # the number moves only from a receipt to a bill, never between receipts
        (receipt["id"], {"source_number": "GR-2026-00009"}),
        # and the source type and id never move
        (receipt["id"], {"source_type": "supplier_bill"}),
        (receipt["id"], {"source_type": "supplier_payment"}),
    ]
    for row_id, values in refused:
        with pytest.raises(DBAPIError, match="may change"):
            with engine.begin() as conn:
                conn.execute(supplier_payable.update().where(
                    supplier_payable.c.company_id == cid,
                    supplier_payable.c.id == row_id).values(**values))
    # The takeover shape itself passes the guard: the receipt's number moves to a bill's.
    with engine.begin() as conn:
        conn.execute(supplier_payable.update().where(
            supplier_payable.c.company_id == cid,
            supplier_payable.c.id == receipt["id"]).values(source_number="BILL-2026-00009"))
    rows = _open_payables(engine, cid)
    assert next(r for r in rows if r["id"] == receipt["id"])["source_number"] == "BILL-2026-00009"

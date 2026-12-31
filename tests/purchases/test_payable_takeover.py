"""A bill that names its goods receipt takes over the receipt's payable.

Goods received 300.00 still owed opens one payable. A bill of 300.00 naming
the receipt takes that payable over: no second payable, no new posting for
the amount, and the receipt's open item now points to the bill. A bill of
320.00 naming it refuses ``bill_differs_from_receipt``. A bill without the
field warns and records a second payable, as before.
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


def _setup(engine, cid) -> None:
    with engine.begin() as conn:
        stock.create_warehouse(company_ctx(conn, company_id=cid), "Main Warehouse", None, default=True)
        iid = new_id()
        conn.execute(m.item.insert().values(id=iid, company_id=cid, name=ITEM,
                                            unit="unit", standard_rate="10.00"))
        stock.make_stock_item(company_ctx(conn, company_id=cid), iid, "moving_average", None)
        conn.execute(m.party.insert().values(id=new_id(), company_id=cid, kind="supplier",
                                             name=SUPPLIER))


def _receive(engine, owner) -> str:
    card = door.act(engine, "record_goods_received", {
        "supplier": SUPPLIER,
        "lines": [{"item": ITEM, "quantity": "30", "rate": "10.00"}],
        "date": GR_DATE, "settlement": "still_owed"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted["data"]["number"]


def _open_payables(engine, cid):
    with engine.connect() as conn:
        supplier_id = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == cid, m.party.c.name == SUPPLIER)).scalar_one()
        return [dict(r) for r in conn.execute(select(supplier_payable).where(
            supplier_payable.c.company_id == cid,
            supplier_payable.c.supplier_id == supplier_id,
            supplier_payable.c.status == "open")).mappings()]


def test_takeover_leaves_one_payable_and_posts_nothing(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    gr_number = _receive(engine, owner)
    card = door.act(engine, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "300.00"}],
        "date": BILL_DATE, "goods_received": gr_number}, owner)
    assert card["kind"] == "card", card
    assert card["warnings"] == ["This bill cannot be cancelled later. Compare it with the supplier's paper first."]
    assert len(card["books"]) == 1 and card["books"][0]["amount"] is None
    assert gr_number in card["books"][0]["text"]
    goods_row = next(r for r in card["rows"] if r["label"] == "Goods received")
    assert gr_number in goods_row["value"] and "300.00" in goods_row["value"]
    owed_row = next(r for r in card["rows"] if r["label"] == f"Owed to {SUPPLIER} after this bill")
    assert owed_row["value"] == "300.00 USD"
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    bill_number = posted["data"]["number"]
    assert posted["ledger"] == []
    rows = _open_payables(engine, cid)
    assert len(rows) == 1
    assert rows[0]["source_type"] == "stock_goods_received"
    assert rows[0]["source_number"] == bill_number
    assert rows[0]["amount"] == rows[0]["outstanding"] == Decimal("300.00")
    from erpclaw_purchases.tables import purchase_bill as bill_table
    with engine.connect() as conn:
        bill_id = conn.execute(select(bill_table.c.id).where(
            bill_table.c.company_id == cid, bill_table.c.number == bill_number)).scalar_one()
        assert conn.execute(select(m.posting.c.id).where(
            m.posting.c.company_id == cid, m.posting.c.voucher_type == "supplier_bill",
            m.posting.c.voucher_id == bill_id)).first() is None
    read = door.act(engine, "get_metric", {"metric": "payables"}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["value"] == "300.00"


def test_takeover_by_number_tail(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    gr_number = _receive(engine, owner)
    assert gr_number == "GR-2026-00001"
    card = door.act(engine, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "300.00"}],
        "date": BILL_DATE, "goods_received": "1"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    rows = _open_payables(engine, cid)
    assert len(rows) == 1
    assert rows[0]["source_type"] == "stock_goods_received"
    assert rows[0]["source_number"] == posted["data"]["number"]


def test_bill_differing_from_receipt_refuses(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    gr_number = _receive(engine, owner)
    res = door.act(engine, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "320.00"}],
        "date": BILL_DATE, "goods_received": gr_number}, owner)
    assert res["kind"] == "refusal", res
    assert res["code"] == "bill_differs_from_receipt"
    assert res["text"] == f"{gr_number} is owed at 300.00; this bill is 320.00."
    assert len(_open_payables(engine, cid)) == 1


def test_bill_without_receipt_warns_and_opens_a_second_payable(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    gr_number = _receive(engine, owner)
    card = door.act(engine, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "300.00"}],
        "date": BILL_DATE}, owner)
    assert card["kind"] == "card", card
    supplier_line, owed_line, advice = card["warnings"]
    assert SUPPLIER in supplier_line and "still owed" in supplier_line
    assert owed_line.startswith("Still owed on")
    assert gr_number in owed_line and "300.00" in owed_line
    assert "goods_received" in advice and "instead of opening a second one" in advice
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    rows = _open_payables(engine, cid)
    assert sorted(r["source_type"] for r in rows) == ["stock_goods_received", "supplier_bill"]
    assert sum((r["outstanding"] for r in rows), Decimal("0")) == Decimal("600.00")
    read = door.act(engine, "get_metric", {"metric": "payables"}, owner)
    assert read["data"]["value"] == "600.00"


def test_unknown_receipt_refuses(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    _receive(engine, owner)
    res = door.act(engine, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "300.00"}],
        "date": BILL_DATE, "goods_received": "GR-2026-00009"}, owner)
    assert res["kind"] == "refusal", res
    assert res["code"] == "goods_receipt_unknown"
    assert len(_open_payables(engine, cid)) == 1


def test_paid_receipt_cannot_be_taken_over(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    gr_number = _receive(engine, owner)
    card = door.act(engine, "pay_supplier", {"supplier": SUPPLIER, "amount": "300.00"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    assert _open_payables(engine, cid) == []
    res = door.act(engine, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "300.00"}],
        "date": BILL_DATE, "goods_received": gr_number}, owner)
    assert res["kind"] == "refusal", res
    assert res["code"] == "goods_receipt_unknown"
    assert gr_number in res["text"]


def test_second_bill_naming_the_same_receipt_refuses(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    gr_number = _receive(engine, owner)
    card = door.act(engine, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "300.00"}],
        "date": BILL_DATE, "goods_received": gr_number}, owner)
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    res = door.act(engine, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "300.00"}],
        "date": BILL_DATE, "goods_received": gr_number}, owner)
    assert res["kind"] == "refusal", res
    assert res["code"] == "goods_receipt_unknown"
    assert len(_open_payables(engine, cid)) == 1


def test_draft_bill_cannot_take_over(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    gr_number = _receive(engine, owner)
    res = door.act(engine, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "300.00"}],
        "date": BILL_DATE, "submit": False, "goods_received": gr_number}, owner)
    assert res["kind"] == "refusal", res
    assert res["code"] == "goods_received_draft"
    assert gr_number in res["text"]


def test_taken_over_bill_is_paid_like_a_bill(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    gr_number = _receive(engine, owner)
    card = door.act(engine, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "300.00"}],
        "date": BILL_DATE, "goods_received": gr_number}, owner)
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    card = door.act(engine, "pay_supplier", {"supplier": SUPPLIER, "amount": "300.00"}, owner)
    assert card["kind"] == "card", card
    paid = door.approve(engine, card["card_id"], card["digest"], owner)
    assert paid["kind"] == "posted", paid
    assert _open_payables(engine, cid) == []
    read = door.act(engine, "get_metric", {"metric": "payables"}, owner)
    assert read["data"]["value"] == "0.00"


@pytest.mark.postgres_only("database triggers")
def test_guard_still_refuses_a_repoint_that_is_not_the_takeover(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    gr_number = _receive(engine, owner)
    card = door.act(engine, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "300.00"}],
        "date": BILL_DATE, "goods_received": gr_number}, owner)
    bill_number = door.approve(engine, card["card_id"], card["digest"], owner)["data"]["number"]
    rows = _open_payables(engine, cid)
    taken = next(r for r in rows if r["source_number"] == bill_number)
    # A taken-over item cannot be repointed again, and no amount moves.
    refused = [
        {"source_number": gr_number},
        {"source_number": "BILL-2026-00009"},
        {"amount": Decimal("999.00")},
    ]
    for values in refused:
        with pytest.raises(DBAPIError, match="may change"):
            with engine.begin() as conn:
                conn.execute(supplier_payable.update().where(
                    supplier_payable.c.company_id == cid,
                    supplier_payable.c.id == taken["id"]).values(**values))

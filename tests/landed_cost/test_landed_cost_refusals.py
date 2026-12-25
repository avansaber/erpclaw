"""Each refusal of the landed-cost card, and nothing written when refused."""
from __future__ import annotations

import pytest
from sqlalchemy import func, select

from erpclaw_core.common import Refusal
from erpclaw_stock import tables as t

from landed_cost_books import (DAY, check_ok, company, lock_through, play, propose, record_bill, receive_gr,
                               setup_books)


def _landed_count(engine, cid) -> int:
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(t.landed_cost).where(
            t.landed_cost.c.company_id == cid)).scalar()


def _base(engine, cid):
    setup_books(engine, cid)
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "12.00"}])
    record_bill(engine, cid, [{"account": "6010", "amount": "60.00"}])


def test_unknown_receipt_asks_with_the_newest(engine):
    cid = company(engine)
    _base(engine, cid)
    with pytest.raises(Refusal) as caught:
        propose(engine, cid, {"receipts": ["GR-2026-00999"], "charge": "60.00", "bill": "BILL-2026-00001"})
    assert caught.value.code == "receipt_unknown"
    assert "GR-2026-00001" in caught.value.options
    assert {"label": "GR-2026-00001", "ref": "GR-2026-00001"} in caught.value.data["choices"]
    assert _landed_count(engine, cid) == 0
    check_ok(engine, cid)


def test_reversed_receipt_is_refused(engine):
    cid = company(engine)
    _base(engine, cid)
    play(engine, cid, {"delivery": "GR-2026-00001"}, "reverse_goods_received")
    with pytest.raises(Refusal) as caught:
        propose(engine, cid, {"receipts": ["GR-2026-00001"], "charge": "60.00", "bill": "BILL-2026-00001"})
    assert caught.value.code == "receipt_reversed"
    check_ok(engine, cid)


def test_item_without_a_method_is_refused(engine):
    from datetime import date
    from decimal import Decimal

    from erpclaw_core import masters
    from erpclaw_core import models as m
    from erpclaw_core.common import company_ctx, new_id, now
    from erpclaw_stock import service as stock

    cid = company(engine)
    _base(engine, cid)
    # A receipt line for an item with no stock row: no real flow makes one, so the rows are
    # written directly and only up to the method check (the value check needs no head or layer).
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_id=cid)
        plain = masters.create_item(ctx, "Plain Service", Decimal("10.00"))
        supplier = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == cid, m.party.c.kind == "supplier")).scalar_one()
        account = conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == cid, m.account.c.number == "2100")).scalar_one()
        warehouse = next(w["id"] for w in stock.warehouses(ctx) if w["name"] == "Main Warehouse")
        voucher = new_id()
        conn.execute(t.voucher.insert().values(
            id=voucher, company_id=cid, kind="goods_received", number="GR-2026-00002",
            posting_date=date(2026, 10, 20), reason=None, created_at=now()))
        conn.execute(t.goods_received.insert().values(
            id=new_id(), company_id=cid, voucher_id=voucher, supplier_id=supplier,
            settlement="still_owed", account_id=account, number="GR-2026-00002"))
        conn.execute(t.entry.insert().values(
            id=new_id(), company_id=cid, item_id=plain, warehouse_id=warehouse, currency="USD",
            posting_date=date(2026, 10, 20), seq=1, direction="in", qty="10", value=Decimal("120.00"),
            qty_after="10", value_after=Decimal("120.00"), voucher_type="stock_goods_received",
            voucher_id=voucher, line_no=1, against_entry_id=None, reverses_entry_id=None,
            created_at=now()))
    with pytest.raises(Refusal) as caught:
        propose(engine, cid, {"receipts": ["GR-2026-00002"], "charge": "60.00", "bill": "BILL-2026-00001"})
    assert caught.value.code == "cost_method_unsupported"


@pytest.mark.parametrize("charge", ["abc", "0", "0.00", "-5", "60.001"])
def test_bad_charges(engine, charge):
    cid = company(engine)
    _base(engine, cid)
    with pytest.raises(Refusal) as caught:
        propose(engine, cid, {"receipts": ["GR-2026-00001"], "charge": charge, "bill": "BILL-2026-00001"})
    assert caught.value.code == "bad_amount"
    assert _landed_count(engine, cid) == 0
    check_ok(engine, cid)


def test_unknown_and_draft_bills(engine):
    cid = company(engine)
    _base(engine, cid)
    with pytest.raises(Refusal) as caught:
        propose(engine, cid, {"receipts": ["GR-2026-00001"], "charge": "60.00", "bill": "BILL-2026-00999"})
    assert caught.value.code == "bill_unknown"
    record_bill(engine, cid, [{"account": "6010", "amount": "60.00"}], submit=False)
    with pytest.raises(Refusal) as caught:
        propose(engine, cid, {"receipts": ["GR-2026-00001"], "charge": "60.00", "bill": "BILL-2026-00002"})
    assert caught.value.code == "bill_not_submitted"
    assert _landed_count(engine, cid) == 0
    check_ok(engine, cid)


def test_two_covering_accounts_ask(engine):
    cid = company(engine)
    setup_books(engine, cid)
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "12.00"}])
    play(engine, cid, {"name": "Travel", "parent": "6000", "number": "6020"}, "add_account")
    record_bill(engine, cid, [{"account": "6010", "amount": "60.00"},
                              {"account": "6020", "amount": "60.00"}])
    with pytest.raises(Refusal) as caught:
        propose(engine, cid, {"receipts": ["GR-2026-00001"], "charge": "60.00", "bill": "BILL-2026-00001"})
    assert caught.value.code == "account_ambiguous"
    assert caught.value.options == ["6010 Freight In", "6020 Travel"]
    assert caught.value.data["choices"] == [{"label": "6010 Freight In", "ref": "6010"},
                                    {"label": "6020 Travel", "ref": "6020"}]
    assert _landed_count(engine, cid) == 0
    check_ok(engine, cid)


def test_charge_above_every_account(engine):
    cid = company(engine)
    _base(engine, cid)
    with pytest.raises(Refusal) as caught:
        propose(engine, cid, {"receipts": ["GR-2026-00001"], "charge": "61.00", "bill": "BILL-2026-00001"})
    assert caught.value.code == "charge_not_on_bill"
    assert "60.00" in caught.value.message
    check_ok(engine, cid)


def test_bill_with_no_expense_line(engine):
    cid = company(engine)
    setup_books(engine, cid)
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "12.00"}])
    play(engine, cid, {"supplier": "Elm Bearing Foundry", "delivery_date": "2026-11-20",
                       "lines": [{"item": "Widget", "quantity": "10", "rate": "10.00"}]},
         "create_purchase_order")
    play(engine, cid, {"order": "PO-2026-00001", "lines": [{"item": "Widget", "received": "10"}],
                       "warehouse": "Main Warehouse", "date": DAY}, "receive_purchase_order")
    record_bill(engine, cid, [{"item": "Widget", "quantity": "2"}])
    with pytest.raises(Refusal) as caught:
        propose(engine, cid, {"receipts": ["GR-2026-00001"], "charge": "60.00", "bill": "BILL-2026-00001"})
    assert caught.value.code == "charge_not_on_bill"
    assert "no expense line" in caught.value.message
    check_ok(engine, cid)


def test_date_before_the_latest_receipt(engine):
    cid = company(engine)
    _base(engine, cid)
    with pytest.raises(Refusal) as caught:
        propose(engine, cid, {"receipts": ["GR-2026-00001"], "charge": "60.00",
                              "bill": "BILL-2026-00001", "date": "2026-10-19"})
    assert caught.value.code == "landed_cost_before_receipt"
    check_ok(engine, cid)


def test_locked_period(engine):
    cid = company(engine)
    _base(engine, cid)
    lock_through(engine, cid, "2026-10-31")
    with pytest.raises(Refusal) as caught:
        propose(engine, cid, {"receipts": ["GR-2026-00001"], "charge": "60.00",
                              "bill": "BILL-2026-00001", "date": DAY})
    assert caught.value.code == "period_closed"


def test_second_voucher_from_a_bill_it_used_up_is_refused(engine):
    cid = company(engine)
    _base(engine, cid)
    play(engine, cid, {"receipts": ["GR-2026-00001"], "charge": "60.00", "bill": "BILL-2026-00001"})
    with pytest.raises(Refusal) as caught:
        propose(engine, cid, {"receipts": ["GR-2026-00001"], "charge": "10.00", "bill": "BILL-2026-00001"})
    assert caught.value.code == "bill_freight_used"
    assert caught.value.message == ("BILL-2026-00001 has 60.00 of freight, and LC-2026-00001 already uses all "
                                    "of it.")
    assert _landed_count(engine, cid) == 1
    check_ok(engine, cid)

"""Shared setup for the order tables tests: fresh ids and valid rows.

The demo books give the company, the items and the chart; a supplier is
added through the door. New rows are written with the owner connection,
since no card writes them yet; each insert passes the table checks and
the branch triggers.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import new_id

STARK = "Stark Manufacturing"
CURRENCY = "USD"
ORDER_DATE = date(2026, 11, 10)
DELIVERY_DATE = date(2026, 11, 20)
RECEIPT_DATE = date(2026, 11, 15)
RETURN_DATE = date(2026, 11, 16)
CREDIT_DATE = date(2026, 11, 17)
CREATED = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
UPDATED = datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc)


def company(engine) -> dict:
    with engine.connect() as conn:
        return dict(conn.execute(select(m.company).where(
            m.company.c.name == STARK)).mappings().one())


def supplier(engine, name: str = "Elm Bearing Foundry") -> dict:
    owner = door.person(engine)
    card = door.act(engine, "add_supplier", {"name": name}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    cid = company(engine)["id"]
    with engine.connect() as conn:
        return dict(conn.execute(select(m.party).where(
            m.party.c.company_id == cid, m.party.c.name == name)).mappings().one())


def item(engine, name: str = "Copper Wire") -> dict:
    cid = company(engine)["id"]
    with engine.connect() as conn:
        return dict(conn.execute(select(m.item).where(
            m.item.c.company_id == cid, m.item.c.name == name)).mappings().one())


def expense_account(engine) -> dict:
    cid = company(engine)["id"]
    with engine.connect() as conn:
        return dict(conn.execute(select(m.account).where(
            m.account.c.company_id == cid, m.account.c.root_type == "expense",
            m.account.c.is_group.is_(False)).order_by(m.account.c.number).limit(1)).mappings().one())


def payable_account(engine) -> dict:
    cid = company(engine)["id"]
    with engine.connect() as conn:
        return dict(conn.execute(select(m.account).where(
            m.account.c.company_id == cid, m.account.c.account_type == "payable")).mappings().one())


def order_row(cid: str, sid: str, number: str = "PO-2026-00001", **over) -> dict:
    row = {"id": new_id(), "company_id": cid, "number": number, "supplier_id": sid,
           "order_date": ORDER_DATE, "delivery_date": DELIVERY_DATE, "currency": CURRENCY,
           "untaxed": Decimal("300.00"), "tax": Decimal("0.00"), "total": Decimal("300.00"),
           "payment_days": None, "terms_note": None, "delivery_note": None, "requester": None,
           "supplier_ref": None, "status": "submitted", "revision": 1, "sent_at": None,
           "confirmed_at": None, "confirmation_no": None, "closed_at": None, "cancelled_at": None,
           "operation_key": new_id(), "created_at": CREATED}
    row.update(over)
    return row


def order_line_row(cid: str, oid: str, iid: str, line_no: int = 1, **over) -> dict:
    row = {"id": new_id(), "company_id": cid, "order_id": oid, "currency": CURRENCY,
           "line_no": line_no, "item_id": iid, "description": None, "quantity": "10",
           "rate": "30.00", "discount_percent": None, "amount": Decimal("300.00"),
           "account_id": None, "warehouse_id": None, "expected_date": DELIVERY_DATE,
           "dimension_set_id": None}
    row.update(over)
    return row


def receipt_row(cid: str, oid: str, sid: str, number: str = "PRN-2026-00001", **over) -> dict:
    row = {"id": new_id(), "company_id": cid, "number": number, "order_id": oid, "supplier_id": sid,
           "receipt_date": RECEIPT_DATE, "warehouse_id": None, "currency": CURRENCY,
           "total": Decimal("180.00"), "status": "open", "operation_key": new_id(),
           "cancel_operation_key": None, "created_at": CREATED}
    row.update(over)
    return row


def receipt_line_row(cid: str, rid: str, olid: str, line_no: int = 1, **over) -> dict:
    row = {"id": new_id(), "company_id": cid, "receipt_id": rid, "order_line_id": olid,
           "currency": CURRENCY, "line_no": line_no, "received": "6", "rejected": "0",
           "accepted": "6", "rate": "30.00", "amount": Decimal("180.00"), "reason": None,
           "stock_entry_id": new_id()}
    row.update(over)
    return row


def return_row(cid: str, rid: str, sid: str, number: str = "RTN-2026-00001", **over) -> dict:
    row = {"id": new_id(), "company_id": cid, "number": number, "receipt_id": rid, "supplier_id": sid,
           "return_date": RETURN_DATE, "currency": CURRENCY, "total": Decimal("60.00"),
           "operation_key": new_id(), "created_at": CREATED}
    row.update(over)
    return row


def return_line_row(cid: str, rid: str, rlid: str, line_no: int = 1, **over) -> dict:
    row = {"id": new_id(), "company_id": cid, "return_id": rid, "receipt_line_id": rlid,
           "currency": CURRENCY, "line_no": line_no, "quantity": "2", "value": Decimal("60.00"),
           "cost": Decimal("60.00"), "reason": None, "stock_entry_id": new_id()}
    row.update(over)
    return row


def credit_row(cid: str, bid: str, sid: str, number: str = "PCN-2026-00001", **over) -> dict:
    row = {"id": new_id(), "company_id": cid, "number": number, "bill_id": bid, "supplier_id": sid,
           "credit_date": CREDIT_DATE, "currency": CURRENCY, "total": Decimal("60.00"),
           "operation_key": new_id(), "created_at": CREATED}
    row.update(over)
    return row


def credit_line_row(cid: str, crid: str, blid: str, line_no: int = 1, **over) -> dict:
    row = {"id": new_id(), "company_id": cid, "credit_id": crid, "bill_line_id": blid,
           "currency": CURRENCY, "line_no": line_no, "quantity": "2", "amount": Decimal("60.00"),
           "clearing": Decimal("60.00")}
    row.update(over)
    return row


def allocation_row(cid: str, crid: str, pid: str, **over) -> dict:
    row = {"id": new_id(), "company_id": cid, "credit_id": crid, "payable_id": pid,
           "currency": CURRENCY, "amount": Decimal("60.00"), "created_at": CREATED}
    row.update(over)
    return row


def settings_row(cid: str, **over) -> dict:
    row = {"company_id": cid, "quantity_percent": "0", "price_percent": "0",
           "bill_needs_order": False, "bill_needs_receipt": True, "updated_at": UPDATED}
    row.update(over)
    return row


def bill_row(cid: str, sid: str, number: str = "BILL-2026-00001", **over) -> dict:
    row = {"id": new_id(), "company_id": cid, "number": number, "supplier_id": sid,
           "bill_date": ORDER_DATE, "due_date": DELIVERY_DATE, "reference": None, "currency": CURRENCY,
           "total": Decimal("250.00"), "status": "draft", "operation_key": new_id(),
           "submit_operation_key": None, "created_at": CREATED, "rate": None,
           "functional_currency": CURRENCY, "functional_total": Decimal("250.00"),
           "cancel_operation_key": None, "hold_reason": None}
    row.update(over)
    return row


def bill_line_row(cid: str, bid: str, aid: str, **over) -> dict:
    row = {"id": new_id(), "company_id": cid, "bill_id": bid, "currency": CURRENCY,
           "account_id": aid, "amount": Decimal("250.00"), "note": None, "line_no": 1,
           "item_id": None, "order_line_id": None, "receipt_line_id": None, "quantity": None,
           "rate": None, "cleared": None}
    row.update(over)
    return row

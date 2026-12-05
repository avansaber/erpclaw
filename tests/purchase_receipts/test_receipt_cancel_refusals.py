"""A billed receipt and a returned receipt refuse their cancel.

These tests write the bill line and the return line the cancel refuses on
as rows, so they do not depend on the bill matching or the supplier returns; the cancel itself is played through the door like every other card.
"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
from sqlalchemy import select

from buying import BOARD, create_order, receive, setup_books

pytestmark = pytest.mark.usefixtures("every_feature")


@pytest.fixture
def books(monkeypatch):
    yield from setup_books(monkeypatch)


def _name_bill_line(eng, receipt_number, bill_number="BILL-2026-00001"):
    """A submitted bill whose line names the receipt's line, as the bill
    matching writes it; only the cancel is under test here."""
    from erpclaw_core import models as m
    from erpclaw_core.common import company_ctx, new_id, now
    from erpclaw_purchases.order_tables import (purchase_order_line, purchase_receipt,
                                                purchase_receipt_line)
    from erpclaw_purchases.tables import purchase_bill, purchase_bill_line

    with eng.begin() as conn:
        ctx = company_ctx(conn)
        receipt = conn.execute(select(purchase_receipt).where(
            purchase_receipt.c.company_id == ctx.company_id,
            purchase_receipt.c.number == receipt_number)).mappings().one()
        line = conn.execute(select(purchase_receipt_line).where(
            purchase_receipt_line.c.company_id == ctx.company_id,
            purchase_receipt_line.c.receipt_id == receipt["id"])).mappings().one()
        order_line = conn.execute(select(purchase_order_line).where(
            purchase_order_line.c.company_id == ctx.company_id,
            purchase_order_line.c.id == line["order_line_id"])).mappings().one()
        account_id = conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == ctx.company_id,
            m.account.c.number == "2300")).scalar_one()
        bill_id = new_id()
        conn.execute(purchase_bill.insert().values(
            id=bill_id, company_id=ctx.company_id, number=bill_number,
            supplier_id=receipt["supplier_id"], bill_date=dt.date(2026, 11, 15),
            due_date=dt.date(2026, 12, 15), currency="USD", total=line["amount"],
            status="draft", rate=None, functional_currency="USD",
            functional_total=line["amount"], opening=False, created_at=now()))
        conn.execute(purchase_bill_line.insert().values(
            id=new_id(), company_id=ctx.company_id, bill_id=bill_id, currency="USD",
            account_id=account_id, amount=line["amount"], line_no=1,
            item_id=order_line["item_id"], order_line_id=line["order_line_id"],
            receipt_line_id=line["id"], quantity=line["accepted"], rate=line["rate"]))
        conn.execute(purchase_bill.update().where(
            purchase_bill.c.id == bill_id).values(status="submitted"))
    return bill_number


def _name_return(eng, receipt_number, return_number="RTN-2026-00001"):
    """A supplier return naming the receipt, as a supplier return writes it;
    only the cancel is under test here."""
    from erpclaw_core.common import company_ctx, new_id, now
    from erpclaw_purchases.order_tables import (purchase_receipt, purchase_receipt_line,
                                                purchase_return, purchase_return_line)

    with eng.begin() as conn:
        ctx = company_ctx(conn)
        receipt = conn.execute(select(purchase_receipt).where(
            purchase_receipt.c.company_id == ctx.company_id,
            purchase_receipt.c.number == receipt_number)).mappings().one()
        line = conn.execute(select(purchase_receipt_line).where(
            purchase_receipt_line.c.company_id == ctx.company_id,
            purchase_receipt_line.c.receipt_id == receipt["id"])).mappings().one()
        return_id = new_id()
        conn.execute(purchase_return.insert().values(
            id=return_id, company_id=ctx.company_id, number=return_number,
            receipt_id=receipt["id"], supplier_id=receipt["supplier_id"],
            return_date=dt.date(2026, 11, 15), currency="USD",
            total=Decimal("30.00"), created_at=now()))
        conn.execute(purchase_return_line.insert().values(
            id=new_id(), company_id=ctx.company_id, return_id=return_id,
            receipt_line_id=line["id"], currency="USD", line_no=1,
            quantity=Decimal("1"), value=Decimal("30.00"), cost=Decimal("30.00"),
            reason="scratched", stock_entry_id=new_id()))


def test_billed_receipt_refuses(books):
    from erpclaw_core import door

    eng, owner = books
    number, _, _ = create_order(eng, owner, [
        {"item": BOARD, "quantity": "10", "rate": "30.00"}])
    _, first = receive(eng, owner, number, [{"item": BOARD, "received": "6"}])
    _, second = receive(eng, owner, number, [{"item": BOARD, "received": "4"}])
    first_number = first["data"]["number"]
    bill = _name_bill_line(eng, first_number)
    refused = door.act(eng, "cancel_purchase_receipt", {"receipt": first_number}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "receipt_billed"
    assert first_number in refused["text"] and bill in refused["text"]
    assert second["data"]["number"] == "PRN-2026-00002"


def test_returned_receipt_refuses(books):
    from erpclaw_core import door

    eng, owner = books
    number, _, _ = create_order(eng, owner, [
        {"item": BOARD, "quantity": "10", "rate": "30.00"}])
    receive(eng, owner, number, [{"item": BOARD, "received": "6"}])
    _, second = receive(eng, owner, number, [{"item": BOARD, "received": "4"}])
    second_number = second["data"]["number"]
    _name_return(eng, second_number)
    refused = door.act(eng, "cancel_purchase_receipt", {"receipt": second_number}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "receipt_returned"
    assert second_number in refused["text"]

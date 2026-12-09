"""Covering a freight bill with an order once a landed cost spread that bill over stock.

A landed cost credits its bill's expense account and moves that freight into
the stock value. Covering the bill's line with an order would put an item on
that line, and a supplier credit of the item would then credit the freight
expense the landed cost already moved into stock. The cover card and its
commit refuse such a bill with `bill_in_landed_cost`, naming the landed cost,
and nothing changes. A bill no landed cost used still covers as before.
"""
from __future__ import annotations

import pytest
from sqlalchemy import func, select

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import Refusal
from erpclaw_purchases import order_tables as ot
from erpclaw_purchases import tables as pt

from landed_cost_books import SUPPLIER, check_ok, company, play, propose, receive_gr, record_bill, sell, setup_books

FREIGHT = [{"account": "6010", "amount": "60.00"}]
LANDED = {"receipts": ["GR-2026-00001"], "charge": "60.00", "bill": "BILL-2026-00001"}
SERVICE = "Freight Service"


def _cover(bill: str) -> dict:
    return {"bill": bill, "order": "PO-2026-00001",
            "lines": [{"bill_line": 1, "item": SERVICE, "quantity": "1", "rate": "60.00"}]}


def _books_state(engine, cid) -> dict:
    """Every posting and ledger line of the company, each bill line's order link, and each order's status."""
    with engine.connect() as conn:
        postings = sorted((row["voucher_type"], row["voucher_id"], row["id"]) for row in conn.execute(
            select(m.posting).where(m.posting.c.company_id == cid)).mappings())
        lines = conn.execute(select(func.count()).select_from(m.ledger_entry).where(
            m.ledger_entry.c.company_id == cid)).scalar()
        bill_lines = sorted(
            (row["bill_id"], row["line_no"], row["order_line_id"], row["item_id"],
             None if row["quantity"] is None else format(row["quantity"], "f"),
             None if row["rate"] is None else format(row["rate"], "f"))
            for row in conn.execute(select(pt.purchase_bill_line).where(
                pt.purchase_bill_line.c.company_id == cid)).mappings())
        orders = {row["number"]: row["status"] for row in conn.execute(select(ot.purchase_order).where(
            ot.purchase_order.c.company_id == cid)).mappings()}
    return {"postings": postings, "lines": lines, "bill_lines": bill_lines, "orders": orders}


def _freight_and_order(engine, cid):
    """Widget received and partly sold, a freight bill of 60.00, and a service order of the same freight."""
    setup_books(engine, cid)
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "12.00"}])
    sell(engine, cid, "Widget", "4", "20.00")
    record_bill(engine, cid, FREIGHT)
    play(engine, cid, {"name": SERVICE, "price": "60.00", "unit": "each", "kind": "service"}, "add_item")
    out = play(engine, cid, {"supplier": SUPPLIER, "delivery_date": "2026-10-30",
                             "lines": [{"item": SERVICE, "quantity": "1", "rate": "60.00",
                                        "account": "Freight In"}]}, "create_purchase_order")[1]
    assert out.data["number"] == "PO-2026-00001", out.data


def test_cover_card_refuses_a_bill_a_landed_cost_used(engine):
    cid = company(engine)
    _freight_and_order(engine, cid)
    assert play(engine, cid, LANDED)[1].data["number"] == "LC-2026-00001"
    before = _books_state(engine, cid)
    with pytest.raises(Refusal) as caught:
        propose(engine, cid, _cover("BILL-2026-00001"), "cover_bill_with_order")
    assert caught.value.code == "bill_in_landed_cost", (caught.value.code, caught.value.message)
    assert "LC-2026-00001" in caught.value.message, caught.value.message
    assert caught.value.message == (
        "BILL-2026-00001 is used by landed cost LC-2026-00001, so its lines cannot be covered with an order. "
        "ERPClaw cannot undo a landed cost or correct this bill yet.")
    assert _books_state(engine, cid) == before
    check_ok(engine, cid)


def test_cover_commit_refuses_once_a_landed_cost_used_the_bill(engine):
    cid = company(engine)
    _freight_and_order(engine, cid)
    card = propose(engine, cid, _cover("BILL-2026-00001"), "cover_bill_with_order")
    assert card.status == "card", card.text
    assert play(engine, cid, LANDED)[1].data["number"] == "LC-2026-00001"
    before = _books_state(engine, cid)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status != "committed", (out.status, out.text)
    assert (out.data or {}).get("code") == "bill_in_landed_cost", (out.status, out.text, out.data)
    assert "LC-2026-00001" in out.text, out.text
    assert "ERPClaw cannot undo a landed cost or correct this bill yet." in out.text, out.text
    assert _books_state(engine, cid) == before
    check_ok(engine, cid)


def test_a_bill_no_landed_cost_used_still_covers(engine):
    cid = company(engine)
    _freight_and_order(engine, cid)
    record_bill(engine, cid, FREIGHT)
    play(engine, cid, LANDED)
    before = _books_state(engine, cid)
    out = play(engine, cid, _cover("BILL-2026-00002"), "cover_bill_with_order")[1]
    assert out.text == "Covered BILL-2026-00002 with PO-2026-00001: 1 line attached, no posting.", out.text
    after = _books_state(engine, cid)
    assert after["postings"] == before["postings"]
    assert after["lines"] == before["lines"]
    assert after["orders"] == {"PO-2026-00001": "closed"}
    with engine.connect() as conn:
        second = conn.execute(select(pt.purchase_bill.c.id).where(
            pt.purchase_bill.c.company_id == cid, pt.purchase_bill.c.number == "BILL-2026-00002")).scalar_one()
    changed = sorted(set(after["bill_lines"]) - set(before["bill_lines"]))
    assert [(row[0], row[1], row[4], row[5]) for row in changed] == [(second, 1, "1", "60.00")]
    assert all(row[2] is not None and row[3] is not None for row in changed)
    check_ok(engine, cid)

"""Cancelling a freight bill that a landed cost spread over stock.

A landed cost credits its bill's expense account and moves that freight into
the stock value, so the bill's own posting no longer stands alone: cancelling
the bill would leave the stock value raised by a charge nobody owes. The
cancel card and its commit refuse such a bill with `bill_in_landed_cost`,
naming the landed cost, and nothing posts. A bill no landed cost used still
cancels as before. Purchases reads the landed costs through stock's read
service, which matches the bill's issued number exactly.
"""
from __future__ import annotations

import pytest
from sqlalchemy import func, select

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.payable_tables import supplier_payable
from erpclaw_core.plugins import call_service
from erpclaw_purchases import MANIFEST as PURCHASES
from erpclaw_purchases import tables as pt

from landed_cost_books import check_ok, company, play, propose, receive_gr, record_bill, sell, setup_books

FREIGHT = [{"account": "6010", "amount": "60.00"}]
LANDED = {"receipts": ["GR-2026-00001"], "charge": "60.00", "bill": "BILL-2026-00001"}


def _books_state(engine, cid) -> dict:
    """Every posting and ledger line of the company, and each bill's status and open payable."""
    with engine.connect() as conn:
        postings = sorted((row["voucher_type"], row["voucher_id"], row["id"]) for row in conn.execute(
            select(m.posting).where(m.posting.c.company_id == cid)).mappings())
        lines = conn.execute(select(func.count()).select_from(m.ledger_entry).where(
            m.ledger_entry.c.company_id == cid)).scalar()
        bills = {row["number"]: row["status"] for row in conn.execute(select(pt.purchase_bill).where(
            pt.purchase_bill.c.company_id == cid)).mappings()}
        payables = {row["source_id"]: (format(row["outstanding"], "f"), row["status"]) for row in conn.execute(
            select(supplier_payable).where(supplier_payable.c.company_id == cid,
                                           supplier_payable.c.source_type == "supplier_bill")).mappings()}
    return {"postings": postings, "lines": lines, "bills": bills, "payables": payables}


def _freight_spread(engine, cid):
    """Widget received and partly sold, a freight bill of 60.00, and a landed cost of 60.00 using it."""
    setup_books(engine, cid)
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "12.00"}])
    sell(engine, cid, "Widget", "4", "20.00")
    record_bill(engine, cid, FREIGHT)


def test_cancel_card_refuses_a_bill_a_landed_cost_used(engine):
    cid = company(engine)
    _freight_spread(engine, cid)
    assert play(engine, cid, LANDED)[1].data["number"] == "LC-2026-00001"
    before = _books_state(engine, cid)
    assert before["bills"] == {"BILL-2026-00001": "submitted"}
    with pytest.raises(Refusal) as caught:
        propose(engine, cid, {"bill": "BILL-2026-00001"}, "cancel_bill")
    assert caught.value.code == "bill_in_landed_cost", (caught.value.code, caught.value.message)
    assert "LC-2026-00001" in caught.value.message, caught.value.message
    assert caught.value.message == (
        "BILL-2026-00001 is used by landed cost LC-2026-00001, so it cannot be cancelled. "
        "Reverse LC-2026-00001 first, then cancel the bill.")
    assert _books_state(engine, cid) == before
    check_ok(engine, cid)


def test_cancel_commit_refuses_once_a_landed_cost_used_the_bill(engine):
    cid = company(engine)
    _freight_spread(engine, cid)
    card = propose(engine, cid, {"bill": "BILL-2026-00001"}, "cancel_bill")
    assert card.status == "card", card.text
    assert play(engine, cid, LANDED)[1].data["number"] == "LC-2026-00001"
    before = _books_state(engine, cid)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status != "committed", (out.status, out.text)
    assert (out.data or {}).get("code") == "bill_in_landed_cost", (out.status, out.text, out.data)
    assert "LC-2026-00001" in out.text, out.text
    assert "Reverse LC-2026-00001 first, then cancel the bill." in out.text, out.text
    assert _books_state(engine, cid) == before
    check_ok(engine, cid)


def test_a_bill_no_landed_cost_used_still_cancels(engine):
    cid = company(engine)
    _freight_spread(engine, cid)
    record_bill(engine, cid, FREIGHT)
    play(engine, cid, LANDED)
    before = _books_state(engine, cid)
    out = play(engine, cid, {"bill": "BILL-2026-00002"}, "cancel_bill")[1]
    assert out.text.startswith("Cancelled BILL-2026-00002 (60.00 USD)"), out.text
    after = _books_state(engine, cid)
    assert after["bills"] == {"BILL-2026-00001": "submitted", "BILL-2026-00002": "cancelled"}
    added = sorted(set(after["postings"]) - set(before["postings"]))
    assert [row[0] for row in added] == ["supplier_bill:reversal"]
    assert after["lines"] == before["lines"] + 2
    with engine.connect() as conn:
        second = conn.execute(select(pt.purchase_bill.c.id).where(
            pt.purchase_bill.c.company_id == cid, pt.purchase_bill.c.number == "BILL-2026-00002")).scalar_one()
    assert after["payables"][second][0] == "0.00"
    assert {key: value for key, value in after["payables"].items() if key != second} == {
        key: value for key, value in before["payables"].items() if key != second}
    check_ok(engine, cid)


def test_stock_names_the_landed_costs_of_a_bill_by_its_issued_number(engine):
    assert "stock.landed_costs_of_bill?" in PURCHASES.uses
    cid = company(engine)
    _freight_spread(engine, cid)
    record_bill(engine, cid, FREIGHT)
    play(engine, cid, LANDED)
    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=cid)

        def read(number: str) -> dict:
            return call_service(ctx, "purchases", "stock.landed_costs_of_bill", {"bill": number})

        posted = conn.execute(select(m.posting.c.voucher_id).where(
            m.posting.c.company_id == cid,
            m.posting.c.voucher_type == "stock_landed_cost")).scalars().all()
        assert len(posted) == 1
        assert read("BILL-2026-00001") == {"numbers": ["LC-2026-00001"], "ids": [str(posted[0])]}
        assert read("bill-2026-00001") == {"numbers": [], "ids": []}
        assert read("BILL-2026-00002") == {"numbers": [], "ids": []}

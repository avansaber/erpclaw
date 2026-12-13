"""After the move an imported order is an order like any other: received and billed, 2300 ends at 0.00; the card
names the supplier's bills from the move; reorder counts the order."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import approvals, door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY
from erpclaw_purchases import tables as pt
from erpclaw_purchases.cancel import CANCEL_NAME

from move_in_support import hold_csv

from open_purchase_order_books import (BOARD, BOARDS, SUPPLIER, books, card_of, on_hand, open_order,  # noqa: F401
                                       order_status, receive, run)

WARNING = ("Elm Bearing Foundry has bills from the move: OLD-B-3 (120.00 USD). If one of them already bills part "
           "of this order, leave this order out: it would be billed again.")


def _balance(eng, number: str, party: str | None = None) -> Decimal:
    """An account's credit balance, for one party when named."""
    with eng.connect() as conn:
        q = select(m.ledger_entry.c.debit, m.ledger_entry.c.credit).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(m.account.c.number == number)
        if party is not None:
            q = q.join(m.party, m.party.c.id == m.ledger_entry.c.party_id).where(m.party.c.name == party)
        rows = conn.execute(q).all()
    return sum((Decimal(r.credit or 0) - Decimal(r.debit or 0) for r in rows), Decimal(0))


def test_an_imported_order_is_received_and_billed_after_the_move(books):
    eng, owner = books
    run(eng, owner, open_order(BOARDS))
    _, posted = receive(eng, owner, "PO-2026-00001", [{"item": BOARD, "received": "10"}])
    assert posted["ledger"][0]["lines"] == [
        {"account": "1300", "name": "Inventory", "side": "debit", "amount": "300.00", "party": None},
        {"account": "2300", "name": "Stock Received Not Billed", "side": "credit", "amount": "300.00",
         "party": None}]
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "date": "2026-11-15",
        "lines": [{"item": BOARD, "quantity": "10", "rate": "30.00", "order": "PO-2026-00001"}]}, owner)
    assert card["kind"] == "card", card
    billed = door.approve(eng, card["card_id"], card["digest"], owner)
    assert billed["kind"] == "posted", billed
    lines = billed["ledger"][0]["lines"]
    assert {"account": "2300", "name": "Stock Received Not Billed", "side": "debit", "amount": "300.00",
            "party": None} in lines
    assert {"account": "2100", "name": "Accounts Payable", "side": "credit", "amount": "300.00",
            "party": SUPPLIER} in lines
    assert _balance(eng, "2300") == Decimal("0.00")
    assert _balance(eng, "2100", SUPPLIER) == Decimal("300.00")
    assert order_status(eng, "PO-2026-00001") == "closed"
    assert on_hand(eng, owner, BOARD) == "50"


def _opening_bills(eng, csv: str) -> None:
    hold_csv(eng, "owner", "elm.csv", csv.encode())
    card = approvals.propose(eng, REGISTRY.contracts["import_movein_open_bills"], {
        "file": "elm.csv", "source": "spreadsheet",
        "column_map": {name: name for name in ("supplier", "old_number", "original_date", "due_date",
                                               "open_amount")}})
    assert card.status == "card", card.text
    out = approvals.approve(eng, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)


def test_bills_from_the_move_are_named_on_the_card(books):
    eng, owner = books
    assert card_of(eng, owner, open_order(BOARDS))["warnings"] == []
    _opening_bills(eng, "supplier,old_number,original_date,due_date,open_amount\n"
                        f"{SUPPLIER},OLD-B-3,2025-12-15,2026-01-14,120.00\n"
                        f"{SUPPLIER},OLD-B-4,2025-12-16,2026-01-15,80.00\n")
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        later = conn.execute(select(pt.purchase_bill.c.number).where(
            pt.purchase_bill.c.company_id == ctx.company_id,
            pt.purchase_bill.c.old_number == "OLD-B-4")).scalar_one()
    cancel = door.act(eng, CANCEL_NAME, {"bill": later}, owner)
    assert cancel["kind"] == "card", cancel
    assert door.approve(eng, cancel["card_id"], cancel["digest"], owner)["kind"] == "posted"
    card = card_of(eng, owner, open_order(BOARDS))
    assert card["warnings"] == [WARNING]
    with eng.begin() as conn:
        masters_ctx = company_ctx(conn)
        from erpclaw_core import masters
        masters.create_party(masters_ctx, "supplier", "City Fasteners")
    assert card_of(eng, owner, open_order(BOARDS, supplier="City Fasteners"))["warnings"] == []


def test_reorder_counts_an_imported_order(books):
    eng, owner = books
    card = door.act(eng, "set_reorder_level", {"item": BOARD, "warehouse": "Main Warehouse", "level": "45",
                                               "quantity": "10"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    found = door.act(eng, "list_reorder_proposals", {}, owner)
    assert found["data"] == {"count": 1}, found
    assert "Circuit Board @ Main Warehouse: 40 available of level 45, suggested 10." in found["text"]
    run(eng, owner, open_order(BOARDS))
    found = door.act(eng, "list_reorder_proposals", {}, owner)
    assert found["data"] == {"count": 0}, found

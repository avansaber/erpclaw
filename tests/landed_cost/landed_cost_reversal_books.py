"""Books for the landed-cost reversal tests: Widget received, partly sold, and a landed cost over it.

Widget 10 at 12.00 on GR-2026-00001, 4 sold at 20.00 (head 6, 72.00), a freight bill of 60.00 to 6010,
and LC-2026-00001 spreading 60.00 over GR-2026-00001: 36.00 to stock, 24.00 stays (head 6, 108.00).
"""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import company_ctx

from landed_cost_books import head_of, play, receive_gr, record_bill, sell, setup_books

LANDED = {"receipts": ["GR-2026-00001"], "charge": "60.00", "bill": "BILL-2026-00001"}
BACK = {"landed_cost": "LC-2026-00001"}


def spread(engine, cid, method: str) -> None:
    setup_books(engine, cid, method=method)
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "12.00"}])
    sell(engine, cid, "Widget", "4", "20.00")
    record_bill(engine, cid, [{"account": "6010", "amount": "60.00"}])
    assert play(engine, cid, LANDED)[1].data["number"] == "LC-2026-00001"
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("6", "108.00")


def balance(engine, cid, number: str) -> str:
    """The account's balance now, debit less credit, as text."""
    from datetime import date

    from erpclaw_core import ledger

    with engine.connect() as conn:
        account = conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == cid, m.account.c.number == number)).scalar_one()
        return format(ledger.balance(company_ctx(conn, company_id=cid), account, date.max), "f")


def landed_cost_id(engine, cid, number: str) -> str:
    """The id of a landed cost by its number: the voucher id its posting and its reversal posting carry."""
    from erpclaw_stock import tables as t

    with engine.connect() as conn:
        return conn.execute(select(t.landed_cost.c.id).where(
            t.landed_cost.c.company_id == cid, t.landed_cost.c.number == number)).scalar_one()


def reversal_posting(engine, cid, number: str) -> list[tuple[str, str, str]]:
    """The reversal posting of a landed cost by its number: account number, side, amount, sorted."""
    voucher_id = landed_cost_id(engine, cid, number)
    with engine.connect() as conn:
        posting = conn.execute(select(m.posting.c.id).where(
            m.posting.c.company_id == cid, m.posting.c.voucher_type == "stock_landed_cost:reversal",
            m.posting.c.voucher_id == voucher_id)).scalar()
        if posting is None:
            return []
        out = []
        for row in conn.execute(select(m.ledger_entry).where(m.ledger_entry.c.posting_id == posting)).mappings():
            num = conn.execute(select(m.account.c.number).where(m.account.c.id == row["account_id"])).scalar_one()
            out.append((num, "debit" if row["debit"] else "credit", format(row["debit"] or row["credit"], "f")))
    return sorted(out)


def stock_rows(engine, cid) -> int:
    """Every stock entry and posting of the company, counted."""
    from sqlalchemy import func

    from erpclaw_stock import tables as t

    with engine.connect() as conn:
        entries = conn.execute(select(func.count()).select_from(t.entry).where(t.entry.c.company_id == cid)).scalar()
        postings = conn.execute(select(func.count()).select_from(m.posting).where(
            m.posting.c.company_id == cid)).scalar()
        marks = conn.execute(select(func.count()).select_from(t.landed_cost_reversal).where(
            t.landed_cost_reversal.c.company_id == cid)).scalar()
    return entries, postings, marks

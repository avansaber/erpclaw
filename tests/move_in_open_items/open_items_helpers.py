"""Shared setup of the open-items tests: the books, the held files, the cards.

The demo books already hold the Temporary Opening account, the customers the files name and the
fiscal periods; each test adds the two suppliers it needs. Cards run through the real
propose-and-approve path against the registered contracts and services.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import approvals, masters
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY

from erpclaw_move_in import tables as movein_tables
from erpclaw_move_in.batches import find_batch

from move_in_support import hold_csv

INVOICES = "import_movein_open_invoices"
BILLS = "import_movein_open_bills"

SUPPLIERS = ["Initech Supply", "Pied Piper Parts"]

INVOICE_MAP = {"Cust": "customer", "Old": "old_number", "Orig": "original_date",
               "Due": "due_date", "Amt": "open_amount"}
BILL_MAP = {"supplier": "supplier", "old_number": "old_number", "original_date": "original_date",
            "due_date": "due_date", "open_amount": "open_amount"}

INVOICES_CSV = ("Cust,Old,Orig,Due,Amt\n"
                "Acme Corporation,QB-101,2025-12-18,2026-01-17,1200.00\n"
                "Hooli,QB-102,2025-11-20,2025-12-20,450.00\n"
                "Acme Corporation,QB-103,2025-12-28,2026-01-27,800.50\n")

BILLS_CSV = ("supplier,old_number,original_date,due_date,open_amount\n"
             "Initech Supply,B-771,2025-12-15,2026-01-14,860.00\n"
             "Pied Piper Parts,B-772,2025-12-22,2026-01-21,220.75\n")


def open_items_module():
    """The open-items module."""
    import erpclaw_move_in.open_items as open_items

    return open_items


def ensure_suppliers(engine) -> None:
    """The two suppliers the bills files name, where the books lack them."""
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        have = {row["name"] for row in masters.suppliers(ctx)}
        for name in SUPPLIERS:
            if name not in have:
                masters.create_party(ctx, "supplier", name)


def prepare(engine):
    """Ready one test: the suppliers the bills files name. Returns the open-items module."""
    ensure_suppliers(engine)
    return open_items_module()


def propose(engine, contract: str, args: dict):
    """Propose through the real path."""
    return approvals.propose(engine, REGISTRY.contracts[contract], args)


def approve(engine, card):
    """Approve through the real path."""
    return approvals.approve(engine, card.approval_id, card.digest)


def run(engine, contract: str, args: dict):
    """One approved card through the real path; the tests fail otherwise."""
    card = propose(engine, contract, args)
    assert card.status == "card", (contract, card.status, card.text)
    out = approve(engine, card)
    assert out.status == "committed", (contract, out.status, out.text)
    return card, out


def refuse(engine, contract: str, args: dict):
    """Propose through the real path; the tests fail unless the preview refuses. Returns the
    refusal."""
    with pytest.raises(Refusal) as caught:
        propose(engine, contract, args)
    return caught.value


def figures(card_dict: dict) -> dict[str, list[str]]:
    """The card's line figures by label, in card order."""
    found: dict[str, list[str]] = {}
    for entry in card_dict.get("amounts", []):
        if entry.get("where") != "lines":
            continue
        found.setdefault(entry.get("label"), []).append(entry.get("value"))
    return found


def books_amounts(card_dict: dict) -> list[str]:
    """The card's books figures, in card order."""
    return [entry.get("value") for entry in card_dict.get("amounts", [])
            if entry.get("where") == "books"]


def filled_pairs(card_dict: dict) -> list[tuple[str, str]]:
    """The card's filled-in field and value pairs."""
    return [(entry.get("field"), entry.get("value")) for entry in card_dict.get("filled_in", [])]


def ledger_lines(engine) -> list[dict]:
    """Each ledger line of the books, in posting order: the account, the side, the value, the
    party's name."""
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        rows = conn.execute(
            select(m.posting.c.seq, m.ledger_entry.c.line_no, m.account.c.number,
                   m.account.c.name, m.ledger_entry.c.debit, m.ledger_entry.c.credit,
                   m.party.c.name.label("party"))
            .join(m.ledger_entry, m.ledger_entry.c.posting_id == m.posting.c.id)
            .join(m.account, m.account.c.id == m.ledger_entry.c.account_id)
            .outerjoin(m.party, m.party.c.id == m.ledger_entry.c.party_id)
            .where(m.posting.c.company_id == ctx.company_id)
            .order_by(m.posting.c.seq, m.ledger_entry.c.line_no)).mappings().all()
    out = []
    for row in rows:
        side, value = ("debit", row["debit"]) if row["debit"] else ("credit", row["credit"])
        out.append({"account": row["number"], "name": row["name"], "side": side,
                    "amount": f"{value:f}", **({"party": row["party"]} if row["party"] else {})})
    return out


def batches(engine) -> list[dict]:
    """Each move-in batch with its rows, oldest first."""
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        found = conn.execute(select(movein_tables.batch).where(
            movein_tables.batch.c.company_id == ctx.company_id).order_by(
                movein_tables.batch.c.number)).mappings().all()
        out = []
        for entry in found:
            lines = conn.execute(select(movein_tables.batch_row).where(
                movein_tables.batch_row.c.batch_id == entry["id"]).order_by(
                    movein_tables.batch_row.c.row_no)).mappings().all()
            out.append({**dict(entry), "rows": [dict(line) for line in lines]})
        return out


def oldest_batch(engine, kind: str) -> dict | None:
    """The oldest committed batch of one kind through the frame's own read, or nothing."""
    with engine.connect() as conn:
        return find_batch(company_ctx(conn), kind)

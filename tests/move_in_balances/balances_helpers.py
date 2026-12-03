"""The balances tests' books and card readers, beside them.

Fresh books in USD from 2026, files held through the hold, cards through
the approvals, batches read back from the move-in tables.
"""
from __future__ import annotations

from conftest import drop_everything, empty_books
from sqlalchemy import select

from erpclaw_core import approvals
from erpclaw_core.common import company_ctx
from erpclaw_core.db import mark_demo
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.setup import create_company

from erpclaw_move_in import tables as movein_tables

from move_in_support import hold_csv

PERSON = "owner"
CONTRACT = "import_movein_balances"

__all__ = ["PERSON", "CONTRACT", "make_books", "finish", "hold", "contract", "propose",
           "approve", "line_figures", "books_amounts", "card_lines", "stored_batches"]


def make_books():
    """Fresh books in USD from 2026, with the move-in plugin on."""
    engine = empty_books()
    create_company(engine, "Move Co", years=range(2026, 2029))
    mark_demo(engine)
    return engine


def finish(engine) -> None:
    drop_everything(engine)
    engine.dispose()


def hold(engine, name: str, text: str) -> dict:
    """Hold CSV text under its file name, as the person dropped it."""
    return hold_csv(engine, PERSON, name, text.encode("utf-8"))


def contract():
    """The balances import contract, as the registry holds it."""
    return REGISTRY.contracts[CONTRACT]


def propose(engine, args: dict):
    """The card for a balances import, as the owner sees it."""
    return approvals.propose(engine, contract(), args)


def approve(engine, outcome):
    """Approve a proposed card with its own digest."""
    return approvals.approve(engine, outcome.approval_id, outcome.digest)


def line_figures(card: dict) -> dict[str, list[str]]:
    """Each card line's label to its recorded amounts, in card order."""
    out: dict[str, list[str]] = {}
    for amount in card.get("amounts", []):
        if amount.get("where") == "lines":
            out.setdefault(amount.get("label"), []).append(amount.get("value"))
    return out


def books_amounts(card: dict) -> list[str]:
    """Every books line's recorded amount, in card order."""
    return [amount.get("value") for amount in card.get("amounts", [])
            if amount.get("where") == "books"]


def card_lines(card: dict) -> dict[str, str]:
    """Each card line's label to its shown value."""
    return {label: value for label, value in card.get("lines", [])}


def stored_batches(engine) -> list[tuple[dict, list[dict]]]:
    """Every committed batch with its rows, oldest first."""
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        found = list(conn.execute(select(movein_tables.batch).where(
            movein_tables.batch.c.company_id == ctx.company_id).order_by(
            movein_tables.batch.c.number)).mappings())
        out = []
        for row in found:
            lines = list(conn.execute(select(movein_tables.batch_row).where(
                movein_tables.batch_row.c.batch_id == row["id"]).order_by(
                movein_tables.batch_row.c.row_no)).mappings())
            out.append((dict(row), [dict(entry) for entry in lines]))
        return out

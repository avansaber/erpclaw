"""Books for the bin tests: a company with Main Warehouse as its default, Widget kept in stock and 100 on hand at
12.00, through the stock-backed sales books; and the small readers the bin tests share."""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "sales_stock"))
sys.path.insert(0, str(TESTS / "stock_reservations"))

from reservation_books import figures as _figures, refused  # noqa: E402,F401
from sales_books import Books  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from erpclaw_core import approvals  # noqa: E402
from erpclaw_core import models as m  # noqa: E402
from erpclaw_core.common import company_ctx  # noqa: E402
from erpclaw_core.contracts import check_answer  # noqa: E402
from erpclaw_core.plugins import REGISTRY  # noqa: E402

DAY = date(2026, 1, 1)


def fresh(engine, name: str = "Bin Co") -> Books:
    """Main Warehouse, the default, holding 100 Widget at 12.00 each, and no bins."""
    b = Books(engine, name)
    b.warehouse("Main Warehouse", b.stock_account("1131", "Raw Materials"), default=True)
    b.item("Widget", "20.00")
    b.receive("Widget", "Main Warehouse", "100", "12.00", DAY)
    return b


def card(b: Books, contract: str, **fields):
    """A card for the contract, which must come back a card."""
    out = approvals.propose(b.engine, REGISTRY.contracts[contract], fields, company_id=b.company)
    assert out.status == "card", (out.status, out.text)
    return out


def approved(b: Books, contract: str, **fields):
    """The card made and approved; the approval must commit."""
    shown = card(b, contract, **fields)
    out = approvals.approve(b.engine, shown.approval_id, shown.digest)
    assert out.status == "committed", (out.status, out.text)
    return shown, out


def read(b: Books, contract: str, **fields):
    """A read contract's result on the company's books; the answer passes the check of the contract's amounts, as at
    the door."""
    c = REGISTRY.contracts[contract]
    with b.engine.connect() as conn:
        out = c.run(company_ctx(conn, company_id=b.company), c.input_model.model_validate(fields))
    check_answer(c, out)
    return out


def ledger_lines(b: Books) -> int:
    """How many ledger lines the company's books hold."""
    with b.engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(m.ledger_entry).where(
            m.ledger_entry.c.company_id == b.company)).scalar_one()


def figures(shown) -> dict:
    """The card's row labels that show figures, with their values; the rows the door adds show none."""
    return {label: values for label, values in _figures(shown).items() if values}


def lines(shown, *labels: str) -> list[list[str]]:
    """The card's rows with these labels, in card order."""
    return [line for line in shown.card["lines"] if line[0] in labels]


def amounts(result) -> list[tuple[str, str, str]]:
    return [(a.what, a.of, a.value) for a in result.amounts]

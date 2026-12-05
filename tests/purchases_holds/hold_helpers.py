"""Small helpers for the bill-hold tests: cards through the real path, and reads of the bill and its item."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import approvals, door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.payable_tables import supplier_payable
from erpclaw_core.plugins import REGISTRY
from erpclaw_purchases import tables as t

SUPPLIER = "Elm Bearing Foundry"


@pytest.fixture
def dated(pinned, monkeypatch):
    """The books' day, fixed for one test."""
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")


def run(engine, contract: str, args: dict):
    card = approvals.propose(engine, REGISTRY.contracts[contract], args)
    assert card.status == "card", (contract, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (contract, out.status, out.text)
    return out


def supplier(engine, name: str = SUPPLIER):
    return run(engine, "add_supplier", {"name": name})


def bill(engine, amount: str, *, supplier_name: str = SUPPLIER, day: str = "2026-11-13",
         submit: bool = True) -> str:
    out = run(engine, "record_bill",
              {"supplier": supplier_name, "date": day,
               "lines": [{"account": "Electricity", "amount": amount}], "submit": submit})
    return out.data["number"]


def owing(engine, first: str = "180.00", second: str = "120.00") -> tuple[str, str]:
    """Two submitted bills of the one supplier, the first older: the hold skips it, payment takes the second."""
    supplier(engine)
    return bill(engine, first), bill(engine, second)


def read_bill(engine, number: str) -> dict:
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        return dict(conn.execute(select(t.purchase_bill).where(
            t.purchase_bill.c.company_id == ctx.company_id,
            t.purchase_bill.c.number == number)).mappings().one())


def read_item(engine, source_type: str, source_id: str) -> dict:
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        return dict(conn.execute(select(supplier_payable).where(
            supplier_payable.c.company_id == ctx.company_id,
            supplier_payable.c.source_type == source_type,
            supplier_payable.c.source_id == source_id)).mappings().one())


def bill_item(engine, number: str) -> dict:
    return read_item(engine, "supplier_bill", read_bill(engine, number)["id"])


def card_lines(card: dict) -> dict:
    return {label: text for label, text in card["lines"]}


def card_figures(card: dict) -> dict:
    """Each amount on the card by its row label, in row order."""
    found: dict[str, list] = {}
    for entry in card["amounts"]:
        found.setdefault(entry["label"], []).append(entry["value"])
    return found

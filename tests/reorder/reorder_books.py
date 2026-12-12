"""Books for the reorder tests: a company with a warehouse, a customer, a supplier, stock items and
stock on hand, through the stock-backed sales books."""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "sales_stock"))

from sales_books import Books  # noqa: E402

from erpclaw_core import approvals, masters  # noqa: E402
from erpclaw_core.common import Refusal, company_ctx  # noqa: E402
from erpclaw_core.plugins import REGISTRY  # noqa: E402
from erpclaw_purchases import order_tables as ot  # noqa: E402
from erpclaw_purchases import reorder  # noqa: E402

DAY = date(2026, 10, 20)


def fresh(engine, name: str = "Reorder Co") -> Books:
    """A company with Main Warehouse as its default, a customer, a supplier, Widget and Gizmo kept in
    stock, and 100 of each on hand."""
    b = Books(engine, name)
    b.warehouse("Main Warehouse", b.stock_account("1131", "Raw Materials"), default=True)
    b.customer("Acme Corporation")
    supplier(b, "Elm Bearing Foundry")
    b.item("Widget", "20.00")
    b.item("Gizmo", "60.00")
    b.receive("Widget", "Main Warehouse", "100", "12.00", DAY)
    b.receive("Gizmo", "Main Warehouse", "100", "40.00", DAY)
    return b


def supplier(b: Books, name: str) -> str:
    with b.engine.begin() as conn:
        pid = masters.create_party(company_ctx(conn, company_id=b.company), "supplier", name)
    b.ids[name] = pid
    return pid


def set_level(b: Books, **fields):
    return b.run("set_reorder_level", **fields)


def proposals(b: Books):
    with b.engine.connect() as conn:
        return reorder.list_reorder_proposals(company_ctx(conn, company_id=b.company),
                                              reorder.ListReorderProposals())


def due_line(b: Books, on: date | None = None):
    with b.engine.connect() as conn:
        out = reorder.reorder_due_work_fn(company_ctx(conn, company_id=b.company),
                                          reorder.ReorderDueWorkIn.model_validate({"date": on}))
    return reorder.ReorderDueWorkOut.model_validate(out).model_dump(mode="json")


def plant_open_line(b: Books, item: str, quantity: str, rate: str) -> dict:
    """A submitted order with one open line that names no warehouse, as the order card wrote lines
    before they carried one: the order and the line go in as rows, so the line keeps no warehouse."""
    from datetime import date as _date

    from sqlalchemy import select

    from erpclaw_core.common import new_id as _new_id
    from erpclaw_core.common import now as _now
    from erpclaw_core.money import quantize as _quantize
    from erpclaw_core.money import to_decimal as _to_decimal
    from erpclaw_core.numbering import next_number as _next_number

    qty, unit = _to_decimal(quantity), _to_decimal(rate)
    with b.engine.begin() as conn:
        ctx = b.ctx(conn)
        total = _quantize(qty * unit, ctx.currency)
        oid = _new_id()
        conn.execute(ot.purchase_order.insert().values(
            id=oid, company_id=b.company, number=_next_number(ctx, "PO", DAY),
            supplier_id=b.ids["Elm Bearing Foundry"], order_date=DAY,
            delivery_date=_date(2026, 11, 20), currency=ctx.currency,
            untaxed=total, tax=_quantize(_to_decimal(0), ctx.currency), total=total,
            status="submitted", revision=1, created_at=_now()))
        conn.execute(ot.purchase_order_line.insert().values(
            id=_new_id(), company_id=b.company, order_id=oid, currency=ctx.currency,
            line_no=1, item_id=b.ids[item], quantity=qty, rate=unit, amount=total,
            expected_date=_date(2026, 11, 20)))
        return dict(conn.execute(select(ot.purchase_order).where(
            ot.purchase_order.c.company_id == b.company,
            ot.purchase_order.c.id == oid)).mappings().one())


def refused(b: Books, contract: str, fields: dict) -> Refusal:
    """The refusal proposing the card raises."""
    with pytest.raises(Refusal) as caught:
        approvals.propose(b.engine, REGISTRY.contracts[contract], dict(fields), company_id=b.company)
    return caught.value


def figures(card) -> dict:
    """The card's row labels with their figure values."""
    return {label: [a["value"] for a in card.card["amounts"]
                    if a.get("where") == "lines" and a.get("label") == label]
            for label, _ in card.card["lines"]}


def amounts(result) -> list[tuple]:
    """A read's amounts as (what, of, value)."""
    return [(a.what, a.of, a.value) for a in result.amounts]

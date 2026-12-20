"""Setup for the opening stock file-way tests: a fresh company, the temporary opening account, warehouses and
stock items, all through the engine's own calls."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from conftest import IS_SQLITE_RUN, empty_books, holds_a_company

from erpclaw_core import ledger, models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.setup import create_company
from erpclaw_stock import service as stock

START = date(2026, 1, 1)


def fresh_company(engine, name: str | None = None) -> str:
    if IS_SQLITE_RUN and holds_a_company(engine):
        engine = empty_books()
    return create_company(engine, name or f"File Co {new_id()[:8]}", "USD", years=range(2026, 2028))


def add_clearing(engine, cid: str) -> str:
    """The temporary opening account 1910, holding the clearing role."""
    with engine.begin() as conn:
        existing = conn.execute(select(m.account.c.id, m.account.c.account_type).where(
            m.account.c.company_id == cid, m.account.c.number == "1910")).mappings().first()
        if existing is not None:
            if existing["account_type"] != "opening_clearing":
                conn.execute(m.account.update().where(
                    m.account.c.company_id == cid, m.account.c.number == "1910").values(
                    account_type="opening_clearing"))
            return existing["id"]
        parent = conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == cid, m.account.c.number == "1000")).scalar_one()
        aid = new_id()
        conn.execute(m.account.insert().values(id=aid, company_id=cid, number="1910",
                                               name="Temporary Opening", root_type="asset",
                                               account_type="opening_clearing", is_group=False, parent_id=parent,
                                               normal_side="debit"))
    return aid


def stocked(engine, cid: str, names: list[str], warehouse: str = "Main Warehouse",
            method: str = "moving_average") -> dict:
    """One warehouse and each named item kept in stock; returns ids by name."""
    from erpclaw_core.masters import create_item

    with engine.begin() as conn:
        ctx = company_ctx(conn, company_id=cid)
        wid = stock.create_warehouse(ctx, warehouse, default=True)
        ids = {"warehouse": wid}
        for name in names:
            iid = create_item(ctx, name, Decimal("1"))
            stock.make_stock_item(ctx, iid, method)
            ids[name] = iid
    return ids


def run_caller(engine, cid: str, lines: list[dict]):
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts["call_opening_stock"], {"lines": lines}, company_id=cid)
    assert card.status == "card", (card.status, card.text)
    return approvals.approve(engine, card.approval_id, card.digest)


def preview_lines(engine, cid: str, lines: list[dict]) -> dict:
    from erpclaw_core.plugins import call_service

    with engine.begin() as conn:
        return call_service(company_ctx(conn, company_id=cid), "openingcaller",
                            "stock.preview_opening_stock", {"lines": lines})


def counts(engine, cid: str) -> tuple:
    from sqlalchemy import func

    from erpclaw_stock import tables as t

    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=cid)
        return tuple(conn.execute(select(func.count()).select_from(tbl).where(
            tbl.c.company_id == ctx.company_id)).scalar() for tbl in (
                t.voucher, t.voucher_line, t.entry, m.posting, m.ledger_entry))


def head_qty_value(engine, cid: str, item_name: str, warehouse_name: str) -> tuple[Decimal, Decimal]:
    from erpclaw_stock import tables as t

    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=cid)
        item_id = conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == cid, m.item.c.name == item_name)).scalar_one()
        wh_id = conn.execute(select(t.warehouse.c.id).where(
            t.warehouse.c.company_id == cid, t.warehouse.c.name == warehouse_name)).scalar_one()
        head = conn.execute(select(t.head).where(
            t.head.c.company_id == cid, t.head.c.item_id == item_id,
            t.head.c.warehouse_id == wh_id)).mappings().one()
        return head["qty"], head["value"]


def voucher_posting_lines(engine, cid: str, voucher_id: str) -> list[dict]:
    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=cid)
        posting = ledger.posting_for_voucher(ctx, "stock_opening", voucher_id)
        rows = conn.execute(select(m.ledger_entry, m.account.c.number, m.account.c.name).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.ledger_entry.c.posting_id == posting["id"]).order_by(m.ledger_entry.c.line_no)).mappings().all()
        return [{"number": r["number"], "name": r["name"], "debit": str(r["debit"]), "credit": str(r["credit"])}
                for r in rows]

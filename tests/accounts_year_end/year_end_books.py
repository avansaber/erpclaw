"""Fresh made-up books for the year-end tests, with the test mark."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id, now
from erpclaw_core.masters import create_party
from erpclaw_core.setup import create_company

COMPANY = "Year End Co"


@pytest.fixture
def books():
    eng = empty_books()
    try:
        create_company(eng, COMPANY)  # fiscal years 2025-2027, plugins on
        db.mark_demo(eng, db.EVAL_MARK)
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


@pytest.fixture
def owner(books):
    return door.person(books)


def ctx_of(conn, name: str = COMPANY):
    return company_ctx(conn, actor="owner", company_name=name)


def post(books, posting_date: date, debit: str, credit: str, amount: str):
    """A balanced journal through the ledger, as setup (the journal action is handled elsewhere)."""
    with books.begin() as conn:
        ctx = ctx_of(conn)
        acc = {n: ledger.account_by_number(ctx, n)["id"] for n in {debit, credit}}
        amt = Decimal(amount)
        return ledger.post(ctx, posting_date, "journal", new_id(),
                           [ledger.Line(acc[debit], debit=amt), ledger.Line(acc[credit], credit=amt)])


def lock(books, through: date) -> int:
    with books.begin() as conn:
        return ledger.lock_through(ctx_of(conn), through)


def close_direct(books, label: int):
    """Close a year through the engine, as setup for a later year's gates."""
    with books.begin() as conn:
        ctx = ctx_of(conn)
        fy = ctx.conn.execute(select(m.fiscal_year).where(
            m.fiscal_year.c.company_id == ctx.company_id, m.fiscal_year.c.label == label)).mappings().one()
        return ledger.close_year(ctx, fy["id"])


def trading_2026(books):
    """The sample books: 4100 Sales credit 50,000.00, 6100 Rent debit 30,000.00."""
    post(books, date(2026, 3, 10), "1100", "4100", "50000.00")
    post(books, date(2026, 6, 5), "6100", "1100", "30000.00")


def ready_2026(books):
    """2025 closed, the 2026 trading posted, every 2026 period locked."""
    trading_2026(books)
    lock(books, date(2025, 12, 31))
    close_direct(books, 2025)
    lock(books, date(2026, 12, 31))


def add_draft(books, number: str = "INV-2026-0041", total: str = "90.00",
              posting_date: date = date(2026, 12, 20)) -> str:
    """A draft sales invoice row, as the drafts gate reads it (unposted)."""
    from erpclaw_sales.tables import invoice

    with books.begin() as conn:
        ctx = ctx_of(conn)
        customer = ctx.conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.kind == "customer")).scalar_one_or_none()
        if customer is None:
            customer = create_party(ctx, "customer", "Draft Customer")
        iid = new_id()
        conn.execute(invoice.insert().values(
            id=iid, company_id=ctx.company_id, number=number, customer_id=customer,
            posting_date=posting_date, due_date=date(2027, 1, 19), currency="USD",
            total=Decimal(total), outstanding=Decimal("0.00"), rate=None,
            functional_currency=ctx.currency, functional_total=Decimal(total),
            functional_outstanding=Decimal("0.00"), status="draft", created_at=now()))
        return iid


def freeze_account(books, number: str) -> None:
    with books.begin() as conn:
        ctx = ctx_of(conn)
        acc = ledger.account_by_number(ctx, number)
        conn.execute(m.account.update().where(m.account.c.id == acc["id"]).values(frozen=True))


def delete_year(books, label: int) -> None:
    """Remove a fiscal year and its periods, as setup for the no-next-year case."""
    with books.begin() as conn:
        ctx = ctx_of(conn)
        fy = ctx.conn.execute(select(m.fiscal_year).where(
            m.fiscal_year.c.company_id == ctx.company_id, m.fiscal_year.c.label == label)).mappings().one()
        conn.execute(m.fiscal_period.delete().where(m.fiscal_period.c.fiscal_year_id == fy["id"]))
        conn.execute(m.fiscal_year.delete().where(m.fiscal_year.c.id == fy["id"]))


def stock_through_door(books, owner, quantity: str, rate: str,
                       supplier: str = "Elm Bearing Foundry", item: str = "Circuit Board"):
    """Stock on hand through the real cards: supplier, stock item, goods received still owed."""
    card = door.act(books, "add_supplier", {"name": supplier}, owner)
    assert card["kind"] == "card", card
    assert door.approve(books, card["card_id"], card["digest"], owner)["kind"] == "posted"
    card = door.act(books, "add_item", {"name": item, "price": rate, "unit": "each",
                                       "kind": "stock", "valuation_method": "fifo"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(books, card["card_id"], card["digest"], owner)["kind"] == "posted"
    card = door.act(books, "record_goods_received", {
        "supplier": supplier, "lines": [{"item": item, "quantity": quantity, "rate": rate}],
        "settlement": "still_owed"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def mismatched_stock(books, owner):
    """On-hand value 1,195.00 against a 1300 Inventory balance of 1,200.00."""
    stock_through_door(books, owner, "10", "119.50")
    post(books, date(2026, 11, 2), "1300", "1100", "5.00")


def year_row(books, label: int) -> dict:
    with books.connect() as conn:
        ctx = ctx_of(conn)
        return dict(ctx.conn.execute(select(m.fiscal_year).where(
            m.fiscal_year.c.company_id == ctx.company_id, m.fiscal_year.c.label == label)).mappings().one())


def period_statuses(books, label: int) -> list[str]:
    with books.connect() as conn:
        ctx = ctx_of(conn)
        fy = year_row(books, label)
        return list(ctx.conn.execute(select(m.fiscal_period.c.status).where(
            m.fiscal_period.c.fiscal_year_id == fy["id"]).order_by(m.fiscal_period.c.start_date)).scalars())

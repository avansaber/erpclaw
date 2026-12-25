"""Books that start on a day of the test's choice, and what the move leaves on that day."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from conftest import drop_everything, empty_books
from sqlalchemy import select

from erpclaw_core import db, door, ledger, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from move_in_support import hold_csv

TB_MAP = {"Account": "account", "Debit": "debit", "Credit": "credit"}
STOCK_MAP = {"Item": "item", "Warehouse": "warehouse", "Qty": "quantity", "Rate": "rate"}
STOCK_CSV = b"Item,Warehouse,Qty,Rate\nCopper Wire,Main Warehouse,100,15.00\n"
# bank 10,000.00 posted, stock 1,500.00 as a check row, equity for both
TB_WITH_STOCK = b"Account,Debit,Credit\n1100,10000.00,\n1300,1500.00,\n3900,,11500.00\n"


def make_books(monkeypatch, books_start: str, today: str = "2026-12-20"):
    """Books that start on `books_start`, the first fiscal year on 1 January of that year."""
    monkeypatch.setenv("ERPCLAW_TODAY", today)
    eng = empty_books()
    setup.create_own_books(eng)
    db.mark_demo(eng, db.EVAL_MARK)
    owner = door.person(eng)
    card = door.act(eng, "set_up_company", {
        "name": "Harborlight Trading", "currency": "USD", "fiscal_year_start_month": 1,
        "date_order": "MDY", "time_zone": "UTC", "books_start": books_start}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return eng, owner


@pytest.fixture(params=["2026-10-01", "2026-01-01"])
def day_books(request, monkeypatch):
    eng, owner = make_books(monkeypatch, request.param)
    try:
        yield eng, owner, date.fromisoformat(request.param)
    finally:
        drop_everything(eng)
        eng.dispose()


def pay(eng, owner, action: str, fields: dict) -> dict:
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    done = door.approve(eng, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    return done


def add_stock_item(eng, owner) -> None:
    pay(eng, owner, "add_item", {"name": "Copper Wire", "unit": "each", "price": "28.00",
                                 "kind": "stock", "valuation_method": "fifo",
                                 "warehouse": "Main Warehouse"})


def import_stock(eng, owner) -> dict:
    hold_csv(eng, owner["name"], "stock.csv", STOCK_CSV)
    return pay(eng, owner, "import_movein_stock", {
        "file": "stock.csv", "source": "spreadsheet", "column_map": STOCK_MAP})


def import_balances(eng, owner, text: bytes = TB_WITH_STOCK) -> dict:
    hold_csv(eng, owner["name"], "tb.csv", text)
    return pay(eng, owner, "import_movein_balances", {
        "file": "tb.csv", "source": "spreadsheet", "column_map": TB_MAP})


def posting_days(eng) -> dict[str, set[date]]:
    """The days of the postings of each kind."""
    out: dict[str, set[date]] = {}
    with eng.connect() as conn:
        for kind, day in conn.execute(select(m.posting.c.voucher_type, m.posting.c.posting_date)):
            out.setdefault(kind, set()).add(day)
    return out


def account_id(eng, number: str) -> str:
    with eng.connect() as conn:
        return ledger.account_by_number(company_ctx(conn), number)["id"]


def post_ordinary(eng, day: date, kind: str, lines: list[tuple[str, str, str]], party: str | None = None):
    """One posting by kind on a day: (account number, debit, credit)."""
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        party_id = None
        if party is not None:
            party_id = conn.execute(select(m.party.c.id).where(
                m.party.c.company_id == ctx.company_id, m.party.c.name == party)).scalar_one()
        made = ledger.post(ctx, day, kind, new_id(), [
            ledger.Line(ledger.account_by_number(ctx, number)["id"], debit=Decimal(debit),
                        credit=Decimal(credit),
                        party_id=party_id if number in ("1200", "2100") else None)
            for number, debit, credit in lines])
        return made.posting_id


def undo_posting(eng, posting_id: str, day: date) -> None:
    with eng.begin() as conn:
        ledger.reverse(company_ctx(conn), posting_id, day)


def held_on(eng, number: str) -> Decimal:
    """All that an account holds, on any day."""
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        return ledger.balance(ctx, ledger.account_by_number(ctx, number)["id"], date.max)

"""Books for the deposit tests, and the reads they share.

Stark Manufacturing in USD, the customers Bright Dental and Hooli, the services refit at 2000.00 and Copper Wire
at 28.00, and the liability account 2160 Customer Deposits the owner adds when the deposit card asks for one.
Today is 2026-11-17. Everything is played through the door, as the owner would.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_core.db import metadata
from erpclaw_sales import tables as t
from erpclaw_sales_quotes import tables as q

from conftest import drop_everything, empty_books

D = Decimal
TODAY = "2026-11-17"
QUOTE = "EST-2026-00001"
DEPOSIT_ACCOUNT = {"name": "Customer Deposits", "parent": "2000", "number": "2160"}


def act(eng, owner, action, fields, day, monkeypatch) -> dict:
    """The card for one action on the given business day, not yet approved."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    return card


def approve(eng, owner, card) -> dict:
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def play(eng, owner, action, fields, day, monkeypatch) -> dict:
    """One approved card on the given business day."""
    return approve(eng, owner, act(eng, owner, action, fields, day, monkeypatch))


def refused(eng, owner, action, fields, day, monkeypatch) -> dict:
    """The refusal of one action on the given business day."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    out = door.act(eng, action, dict(fields), owner)
    assert out["kind"] == "refusal", out
    return out


def read(eng, owner, action, fields, day, monkeypatch) -> dict:
    """One read answer on the given business day."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    out = door.act(eng, action, dict(fields), owner)
    assert out["kind"] == "read", out
    return out


@pytest.fixture
def books(monkeypatch):
    """Stark Manufacturing in USD, two customers, two service items (refit at 2000.00, Copper Wire at 28.00), and
    2160 Customer Deposits under the liabilities. Today is 2026-11-17."""
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        play(eng, owner, "set_up_company",
             {"name": "Stark Manufacturing", "currency": "USD", "fiscal_year_start_month": 1,
              "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"},
             "2025-01-01", monkeypatch)
        for name in ("Bright Dental", "Hooli"):
            play(eng, owner, "add_customer", {"name": name}, "2025-01-01", monkeypatch)
        for name, price in (("refit", "2000.00"), ("Copper Wire", "28.00")):
            play(eng, owner, "add_item",
                 {"name": name, "price": price, "unit": "each", "kind": "service"},
                 "2025-01-01", monkeypatch)
        play(eng, owner, "add_account", dict(DEPOSIT_ACCOUNT), "2025-01-01", monkeypatch)
        monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
        assert door.books_marked(eng) is True
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


# ---------------------------------------------------------------- steps the tests share

def quote(eng, owner, monkeypatch, day=TODAY, customer="Bright Dental", items=None, **extra) -> str:
    """A quote for one refit (2,000.00) unless other items are named; its number."""
    fields = {"customer": customer,
              "items": items or [{"item": "refit", "quantity": "1"}], **extra}
    return play(eng, owner, "create_estimate", fields, day, monkeypatch)["data"]["number"]


def deposit(eng, owner, monkeypatch, day=TODAY, estimate=QUOTE, **fields) -> dict:
    """A deposit on the quote into 2160, approved: the posted answer."""
    return play(eng, owner, "request_deposit",
                {"estimate": estimate, "account": "2160", **fields}, day, monkeypatch)


def pay(eng, owner, monkeypatch, number, amount, day=TODAY) -> dict:
    return play(eng, owner, "record_payment", {"invoice": number, "amount": amount}, day, monkeypatch)


def convert(eng, owner, monkeypatch, day="2026-11-20", estimate=QUOTE) -> tuple[dict, dict]:
    """The conversion's card and its posted answer."""
    card = act(eng, owner, "convert_estimate", {"estimate": estimate}, day, monkeypatch)
    return card, approve(eng, owner, card)


# ---------------------------------------------------------------- reading the books

def rows(card) -> list[tuple[str, str]]:
    return [(row["label"], row["value"]) for row in card["rows"]]


def estimate(eng, number=QUOTE) -> dict:
    with eng.connect() as conn:
        return dict(conn.execute(select(q.estimate).where(
            q.estimate.c.number == number)).mappings().one())


def invoice(eng, number) -> dict:
    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(
            t.invoice.c.number == number)).mappings().one())


def invoice_lines(eng, inv_id) -> list[dict]:
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.invoice_line).where(
            t.invoice_line.c.invoice_id == inv_id).order_by(
            t.invoice_line.c.line_no)).mappings()]


def account_id(eng, number) -> str:
    with eng.connect() as conn:
        return conn.execute(select(m.account.c.id).where(m.account.c.number == number)).scalar_one()


def tax_account(eng, tax) -> str:
    """The liability account number of a tax, as its rate names it."""
    rate = metadata.tables["tax_rate"]
    with eng.connect() as conn:
        aid = conn.execute(select(rate.c.liability_account_id).where(
            rate.c.name == tax).limit(1)).scalar_one()
        return conn.execute(select(m.account.c.number).where(m.account.c.id == aid)).scalar_one()


def posting(eng, voucher_type, voucher_id) -> list[tuple[str, str, Decimal, str | None]]:
    """A voucher's posting as (account number, side, amount, party name), by account number then side."""
    le, p, a, party = m.ledger_entry, m.posting, m.account, m.party
    with eng.connect() as conn:
        found = conn.execute(select(a.c.number, le.c.debit, le.c.credit, party.c.name)
                             .join(p, p.c.id == le.c.posting_id)
                             .join(a, a.c.id == le.c.account_id)
                             .outerjoin(party, party.c.id == le.c.party_id)
                             .where(p.c.voucher_type == voucher_type,
                                    p.c.voucher_id == voucher_id)).all()
    return sorted(((r.number, "debit" if r.debit else "credit", r.debit or r.credit, r.name) for r in found),
                  key=lambda r: (r[0], r[1]))


def by_account(lines) -> dict[tuple[str, str], Decimal]:
    """A posting summed by account and side, so one leg or two of the same account read the same."""
    out: dict[tuple[str, str], Decimal] = {}
    for number, side, amount, _party in lines:
        out[(number, side)] = out.get((number, side), D("0.00")) + amount
    return out


def balance(eng, number) -> Decimal:
    """The account's debits less its credits over the whole ledger."""
    le = m.ledger_entry
    aid = account_id(eng, number)
    with eng.connect() as conn:
        found = conn.execute(select(le.c.debit, le.c.credit).where(le.c.account_id == aid)).all()
    return sum((D(str(r.debit)) - D(str(r.credit)) for r in found), D("0.00"))


def deposit_rows(eng) -> list[dict]:
    """Every row of the deposit table, oldest first."""
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.invoice_deposit).order_by(
            t.invoice_deposit.c.created_at, t.invoice_deposit.c.id)).mappings()]


def tax_rows(eng, voucher_id) -> list[tuple[str, Decimal, str]]:
    """An invoice's stored tax rows as (kind, amount, tax version id), in line and kind order."""
    line = metadata.tables["tax_line"]
    with eng.connect() as conn:
        found = conn.execute(select(line.c.kind, line.c.amount, line.c.tax_rate_id).where(
            line.c.voucher_type == "sales_invoice", line.c.voucher_id == voucher_id).order_by(
            line.c.line_no, line.c.kind)).all()
    return [(r.kind, D(str(r.amount)), r.tax_rate_id) for r in found]


def tax_versions(eng, tax) -> list[dict]:
    """Every version of a tax, oldest first."""
    rate = metadata.tables["tax_rate"]
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(rate).where(rate.c.name == tax).order_by(
            rate.c.start_date.asc().nulls_first())).mappings()]

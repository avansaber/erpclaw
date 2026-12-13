"""Books for the revaluation tests: USD books with a euro invoice and a euro bill in November 2026.

Stored rates: EUR 1.08 from 5 Nov 2026 and 1.09 from 20 Nov. Rhein Motoren GmbH owes an invoice of 400.00 EUR of
10 Nov (432.00 in the books); Berlin Parts is owed a bill of 800.00 EUR for Electricity of 14 Nov (864.00)."""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

from sqlalchemy import func, select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx

CUSTOMER = "Rhein Motoren GmbH"
SUPPLIER = "Berlin Parts"


def approve(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def build(monkeypatch, tmp_path, *, today="2026-12-10"):
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-25")
    eng = empty_books()
    setup.create_own_books(eng)
    db.mark_demo(eng, db.EVAL_MARK)
    owner = door.person(eng)
    approve(eng, owner, "set_up_company", {
        "name": "Revaluation Co", "currency": "USD", "fiscal_year_start_month": 1, "date_order": "MDY",
        "time_zone": "UTC", "books_start": "2025-01-01"})
    approve(eng, owner, "add_customer", {"name": CUSTOMER})
    approve(eng, owner, "add_supplier", {"name": SUPPLIER})
    approve(eng, owner, "add_item", {"name": "Gearbox", "price": "400.00"})
    for rate, day in (("1.08", "2026-11-05"), ("1.09", "2026-11-20")):
        approve(eng, owner, "set_exchange_rate", {"currency": "EUR", "rate": rate, "date": day})
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-10")
    _, posted = approve(eng, owner, "create_invoice", {
        "customer": CUSTOMER, "items": [{"item": "Gearbox", "quantity": "1", "rate": "400.00"}], "currency": "EUR"})
    invoice = posted["data"]["number"]
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-25")
    _, posted = approve(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "800.00"}],
        "date": "2026-11-14", "currency": "EUR"})
    bill = posted["data"]["number"]
    monkeypatch.setenv("ERPCLAW_TODAY", today)
    return eng, owner, invoice, bill


def close(eng) -> None:
    drop_everything(eng)
    eng.dispose()


def account_balance(eng, number: str, as_of: str, party: str | None = None) -> Decimal:
    """Debit less credit of the account's ledger lines dated on or before the day, optionally for one party."""
    e, p, a = m.ledger_entry, m.posting, m.account
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        q = select(e.c.functional_debit, e.c.functional_credit).join(p, p.c.id == e.c.posting_id).join(
            a, a.c.id == e.c.account_id).where(
            e.c.company_id == ctx.company_id, a.c.number == number,
            p.c.posting_date <= dt.date.fromisoformat(as_of))
        if party is not None:
            q = q.join(m.party, m.party.c.id == e.c.party_id).where(m.party.c.name == party)
        return sum((r[0] - r[1] for r in conn.execute(q)), Decimal(0))


def posting_lines(eng, voucher_type: str) -> list[tuple[str, str, str, str | None]]:
    """Every posting of the type, in order, as (date, account number, side and amount, party name) per line."""
    e, p, a = m.ledger_entry, m.posting, m.account
    with eng.connect() as conn:
        rows = conn.execute(select(p.c.posting_date, p.c.voucher_id, a.c.number, e.c.functional_debit,
                                   e.c.functional_credit, m.party.c.name).select_from(
            e.join(p, p.c.id == e.c.posting_id).join(a, a.c.id == e.c.account_id).outerjoin(
                m.party, m.party.c.id == e.c.party_id)).where(p.c.voucher_type == voucher_type).order_by(
            p.c.seq, e.c.line_no)).all()
    return [(r[0].isoformat(), r[1], r[2], f"debit {r[3]}" if r[3] else f"credit {r[4]}", r[5]) for r in rows]


def count_postings(eng) -> int:
    with eng.connect() as conn:
        return conn.execute(select(func.count()).select_from(m.posting)).scalar_one()


def card_text(card: dict) -> str:
    return repr(card)

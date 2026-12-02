"""Books and readers for the sales services tests: own books with two customers, two service items and a
clearing account, played through the door."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select, update

from erpclaw_core import db, door, ledger, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.models import ACCOUNT_TYPES
from erpclaw_sales import tables as t

from sales_caller_plugin import CALLER, caller_plugin
from conftest import drop_everything, empty_books
from service_plugins import install  # tests/ is on the path

CLEARING_NUMBER = "1195"
CLEARING_NAME = "Stripe Clearing"
# The clearing role arrives with the core schema; until then the tests run the same flows against a bank-typed
# clearing account, and the service accepts both types either way.
CLEARING_TYPE = "provider_clearing" if "provider_clearing" in ACCOUNT_TYPES else "bank"


def _play(eng, owner, action, fields, monkeypatch, day="2026-11-15"):
    """One approved card on the given business day."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _refuse(eng, owner, action, fields):
    refused = door.act(eng, action, dict(fields), owner)
    assert refused["kind"] == "refusal", refused
    return refused


def _add_clearing(eng):
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        parent = ledger.account_by_number(ctx, "1000")["id"]
        conn.execute(m.account.insert().values(
            id=f"acct-{CLEARING_NUMBER}", company_id=ctx.company_id, number=CLEARING_NUMBER,
            name=CLEARING_NAME, root_type="asset", account_type=CLEARING_TYPE,
            is_group=False, parent_id=parent))


@pytest.fixture
def books(monkeypatch):
    """Made-up books: Acme Services in USD, Hooli and Pied Piper, Support at 45.00 and License at 120.00
    (services), and a 1195 clearing account. Today is 2026-11-15."""
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Acme Services", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"},
              monkeypatch, "2025-01-01")
        for name in ("Hooli", "Pied Piper"):
            _play(eng, owner, "add_customer", {"name": name}, monkeypatch, "2025-01-01")
        for name, price in (("Support", "45.00"), ("License", "120.00")):
            _play(eng, owner, "add_item",
                  {"name": name, "price": price, "unit": "each", "kind": "service"},
                  monkeypatch, "2025-01-01")
        _add_clearing(eng)
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


@pytest.fixture
def caller(books, monkeypatch):
    """The books with the planted caller installed."""
    eng, owner = books
    install(monkeypatch, eng, caller_plugin())
    return eng, owner


def _invoice_for(eng, owner, monkeypatch, customer, items, day="2026-11-10"):
    """A submitted invoice for the customer; returns its number."""
    _, posted = _play(eng, owner, "create_invoice",
                      {"customer": customer, "items": items}, monkeypatch, day)
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    return posted["data"]["number"]


def _collect(eng, owner, monkeypatch, items, day="2026-11-15"):
    return _play(eng, owner, "caller_collect", {"items": items}, monkeypatch, day)


def _repay(eng, owner, monkeypatch, items, day="2026-11-16"):
    return _play(eng, owner, "caller_repay", {"items": items}, monkeypatch, day)


def _preview(eng, service, fields):
    """A read service through the boundary, as the caller's preview calls it."""
    from erpclaw_core.plugins import call_service

    with eng.connect() as conn:
        return call_service(company_ctx(conn), CALLER, service, dict(fields))


def _service_input(item):
    """A card item as the service takes it: the amount as money."""
    out = dict(item)
    out["amount"] = {"value": item["amount"], "currency": item["currency"]}
    del out["currency"]
    return out


def _party_id(eng, name):
    with eng.connect() as conn:
        return conn.execute(select(m.party.c.id).where(m.party.c.name == name)).scalar_one()


def _account_id(eng, number):
    with eng.connect() as conn:
        return conn.execute(select(m.account.c.id).where(m.account.c.number == number)).scalar_one()


def _account(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(m.account).where(m.account.c.number == number)).mappings().one())


def _invoice(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(t.invoice.c.number == number)).mappings().one())


def _payment(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.payment).where(t.payment.c.number == number)).mappings().one())


def _refund(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.refund).where(t.refund.c.number == number)).mappings().one())


def _refund_allocations(eng, refund_id):
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.refund_allocation).where(
            t.refund_allocation.c.refund_id == refund_id)).mappings()]


def _posting_lines(eng, voucher_type, voucher_id):
    """(account number, side, amount, party name) of a posting, in line order."""
    le, p, a, party = m.ledger_entry, m.posting, m.account, m.party
    with eng.connect() as conn:
        rows = conn.execute(select(a.c.number, le.c.debit, le.c.credit, party.c.name)
                            .join(p, p.c.id == le.c.posting_id).join(a, a.c.id == le.c.account_id)
                            .outerjoin(party, party.c.id == le.c.party_id)
                            .where(p.c.voucher_type == voucher_type, p.c.voucher_id == voucher_id)
                            .order_by(le.c.line_no)).all()
    return [(r.number, "debit" if r.debit else "credit", r.debit or r.credit, r.name) for r in rows]


def _account_balance(eng, number):
    """The account's debit-less-credit over every posting."""
    le, a = m.ledger_entry, m.account
    with eng.connect() as conn:
        rows = conn.execute(select(le.c.debit, le.c.credit).join(a, a.c.id == le.c.account_id)
                            .where(a.c.number == number)).all()
    return sum((r.debit - r.credit for r in rows), Decimal("0"))


def _audit_rows(eng, action, document_id):
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(m.audit_log).where(
            m.audit_log.c.action == action, m.audit_log.c.document_id == document_id)
            .order_by(m.audit_log.c.at)).mappings()]


def _freeze(eng, number):
    with eng.begin() as conn:
        conn.execute(update(m.account).where(m.account.c.number == number).values(frozen=True))

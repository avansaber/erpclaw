"""Shared steps of the results card tests: new books, payments switched on, and planted provider results.

The books are made through the door: the company, the customers, the items and the invoices, the savings
account a payout may go to, and `set_up_payments` for the clearing, fee and chargeback accounts. The provider's
replies are planted rows: a provider's setting, a pay link and each staged result. The sales payment and refund
services and the transfer service are the real ones, so every allocation, invoice status and ledger line is
the real one.
"""
from __future__ import annotations

import datetime as dt
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import delete, select

from conftest import drop_everything, empty_books

from erpclaw_core import db, door, ledger, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id, now
from erpclaw_core.plugins import load_plugins

from erpclaw_payments import results as _results
from erpclaw_payments import tables as t

DAY = "2026-11-15"
# A payout's arrival day whose failure window has passed on DAY: Stripe can fail a paid payout within 5 business days,
# so a payout posts only from the day after the 5th business day after its arrival (Friday 6 Nov: from 14 Nov).
ARRIVED = "2026-11-06"
CLEARING = {"stripe": "1195", "paypal": "1196"}
BANK_NUMBER = "1100"
SAVINGS_NUMBER, SAVINGS_NAME = "1110", "Savings 4421"


def play(engine, owner, action: str, fields: dict, day: str, monkeypatch):
    """Propose a card and approve it; both steps must land."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(engine, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _switch_on_payments(engine, owner) -> None:
    card = door.act(engine, "switch_on_plugin", {"plugin": "payments"}, owner)
    if card["kind"] == "card":
        done = door.approve(engine, card["card_id"], card["digest"], owner)
        assert done["kind"] == "posted", done


@pytest.fixture
def stage(monkeypatch):
    """New books with payments switched on and its accounts made, and no provider set up yet."""
    load_plugins()
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    engine = empty_books()
    try:
        setup.create_own_books(engine)
        db.mark_demo(engine, db.EVAL_MARK)
        owner = door.person(engine)
        play(engine, owner, "set_up_company",
             {"name": "Carding Ltd", "currency": "USD", "fiscal_year_start_month": 1,
              "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"}, "2025-01-01",
             monkeypatch)
        play(engine, owner, "add_account",
             {"name": SAVINGS_NAME, "parent": "1000", "number": SAVINGS_NUMBER}, DAY, monkeypatch)
        play(engine, owner, "change_account", {"account": SAVINGS_NUMBER, "role": "bank"}, DAY, monkeypatch)
        _switch_on_payments(engine, owner)
        play(engine, owner, "set_up_payments", {}, DAY, monkeypatch)
        # The accounts stay; each test sets up the providers it needs.
        with engine.begin() as conn:
            conn.execute(delete(t.setting))
        yield engine, owner
    finally:
        drop_everything(engine)
        engine.dispose()


def add_customer(engine, owner, name: str, monkeypatch, day: str = DAY):
    play(engine, owner, "add_customer", {"name": name}, day, monkeypatch)


def add_item(engine, owner, name: str, price: str, monkeypatch, day: str = DAY):
    play(engine, owner, "add_item",
         {"name": name, "price": price, "unit": "each", "kind": "service"}, day, monkeypatch)


def make_invoice(engine, owner, customer: str, amount: str, monkeypatch, day: str = DAY) -> str:
    _, posted = play(engine, owner, "create_invoice",
                     {"customer": customer,
                      "items": [{"item": "Widget", "quantity": "1", "rate": amount}]},
                     day, monkeypatch)
    return posted["data"]["number"]


def set_up_provider(engine, provider: str, payout: str = BANK_NUMBER) -> None:
    """Plant the provider's setting: its clearing account and its payout account."""
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        clearing = ledger.account_by_number(ctx, CLEARING[provider])
        bank = ledger.account_by_number(ctx, payout)
        conn.execute(t.setting.insert().values(
            id=new_id(), company_id=ctx.company_id, provider=provider,
            clearing_account_id=clearing["id"], payout_account_id=bank["id"], sandbox=False,
            set_at=now()))


_STAGED_SEQ = 0


def plant_link(engine, provider: str, invoice: str, customer: str, amount: str,
               state: str = "paid") -> str:
    """Plant a pay link row; its customer and invoice already stand in the books."""
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        party = ctx.conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.kind == "customer",
            m.party.c.name == customer)).scalar_one()
        link_id = new_id()
        conn.execute(t.link.insert().values(
            id=link_id, company_id=ctx.company_id, provider=provider, invoice_number=invoice,
            customer_id=party, currency=ctx.currency, amount=amount, idempotency_key=new_id(),
            provider_link_id=f"plink_{link_id[:8]}", url=f"https://pay.example/{link_id[:8]}",
            state=state, off_confirmed=None if state != "off" else True,
            created_at=now(), changed_at=now()))
        return link_id


def plant_finding(engine, provider: str, kind: str, object_id: str, amount: str, *,
                  charge: str | None = None, link_id: str | None = None, invoice: str | None = None,
                  fee: str | None = None, occurred: str = DAY, arrival: str | None = None,
                  currency: str = "USD", state: str = "staged", posted_ref: str | None = None,
                  staged_at: datetime | None = None) -> str:
    """Plant a staged provider result; each call stages later than the last unless told."""
    global _STAGED_SEQ
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        _STAGED_SEQ += 1
        moment = staged_at or (datetime(2026, 11, 15, 8, 0, tzinfo=timezone.utc)
                               + dt.timedelta(seconds=_STAGED_SEQ))
        finding_id = new_id()
        conn.execute(t.finding.insert().values(
            id=finding_id, company_id=ctx.company_id, provider=provider, kind=kind,
            object_id=object_id, charge_id=charge, link_id=link_id, invoice_number=invoice,
            currency=currency, amount=Decimal(amount),
            fee=Decimal(fee) if fee is not None else None,
            occurred_on=date.fromisoformat(occurred),
            arrival_on=date.fromisoformat(arrival) if arrival else None, state=state,
            posted_ref=posted_ref, staged_at=moment, posted_at=None))
        return finding_id


def finding_row(engine, finding_id: str) -> dict:
    with engine.connect() as conn:
        return dict(conn.execute(select(t.finding).where(t.finding.c.id == finding_id)).mappings().one())


def invoice_row(engine, number: str) -> dict:
    from erpclaw_sales import tables as sales_tables

    with engine.connect() as conn:
        ctx = company_ctx(conn)
        return dict(conn.execute(select(sales_tables.invoice).where(
            sales_tables.invoice.c.company_id == ctx.company_id,
            sales_tables.invoice.c.number == number)).mappings().one())


def ledger_lines(posted: dict) -> list[tuple[str, str, str, str | None]]:
    """Every new ledger line of a posted answer: account, side, amount, party."""
    return [(line["account"], line["side"], line["amount"], line.get("party"))
            for posting in posted["ledger"] for line in posting["lines"]]


def figures(card: dict) -> dict[str, list[str]]:
    """Each card row label with the amounts of every row carrying it, in card order."""
    found: dict[str, list[str]] = {}
    for row in card["rows"]:
        found.setdefault(row["label"], []).extend(row["amounts"])
    return found


def books_amounts(card: dict) -> list[str]:
    return [entry["amount"] for entry in card["books"]]


def post_results(engine, owner, fields: dict | None = None):
    """Propose the results card and approve it; both steps must land."""
    card = door.act(engine, _results.NAME, dict(fields or {}), owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted

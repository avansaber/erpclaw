"""A recurring run that mails names and prices the mail in the schedule's currency.

A foreign-currency schedule with email on: the queued message shows every
figure at the invoice currency's scale and names that currency on the total,
as the make card does. Both send paths are covered: the plain run (mailed by
service.create_invoice) and the run with files (mailed by recurring.commit_make
itself). Made-up books only.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core import uploads as core_uploads
from erpclaw_core.common import company_ctx

from file_samples import PDF

CUSTOMER = "Hooli"
ITEM = "Copper Wire"
RUN_DAY = "2026-12-01"
LINE = "  2 x Copper Wire @ 50.00 = 100.00"
TOTAL = "Total: 100.00 EUR"


def _play(eng, owner, action, fields, monkeypatch, day="2026-11-15"):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _hold(eng, name, data, person="owner"):
    with eng.begin() as conn:
        return core_uploads.hold(company_ctx(conn), person, name, data)


def _schedule(eng, owner, monkeypatch, **extra):
    _play(eng, owner, "set_exchange_rate",
          {"currency": "EUR", "rate": "1.1", "date": RUN_DAY}, monkeypatch, RUN_DAY)
    fields = {"customer": CUSTOMER,
              "items": [{"item": ITEM, "quantity": "2", "rate": "50.00"}],
              "currency": "EUR", "unit": "month", "start_date": RUN_DAY,
              "email": True}
    fields.update(extra)
    _, posted = _play(eng, owner, "create_recurring_invoice", fields, monkeypatch)
    return posted["data"]["number"]


def _mail(eng):
    with eng.connect() as conn:
        queued = conn.execute(select(m.outbox).where(
            m.outbox.c.slot == "send_message")).mappings().all()
    assert len(queued) == 1, queued
    return dict(queued[0])


def _invoice(eng, number):
    from erpclaw_sales import tables as t

    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(
            t.invoice.c.number == number)).mappings().one())


def test_recurring_run_email_is_in_schedule_currency(engine, monkeypatch):
    """On main the run mailed "Total: 100.00 USD" for a 100.00 EUR invoice."""
    owner = door.person(engine)
    _schedule(engine, owner, monkeypatch)
    card, made = _play(engine, owner, "make_due_invoices", {"date": RUN_DAY},
                       monkeypatch, RUN_DAY)
    assert len(made["data"]["invoices"]) == 1
    inv_no = made["data"]["invoices"][0]["invoice"]
    items = [r["value"] for r in card["rows"] if r["label"] == "Item"]
    assert f"2 x Copper Wire @ 50.00 = 100.00 EUR" in items[0], items
    inv = _invoice(engine, inv_no)
    assert inv["currency"] == "EUR" and inv["total"] == Decimal("100.00")
    message = _mail(engine)
    assert message["recipient"] == "payables@hooli.example"
    assert LINE in message["body"].split("\n"), message["body"]
    assert TOTAL in message["body"].split("\n"), message["body"]
    assert "USD" not in message["body"], message["body"]


def test_recurring_run_with_files_email_is_in_schedule_currency(engine, monkeypatch):
    """The run that carries files mails from recurring itself: same currency."""
    owner = door.person(engine)
    number = _schedule(engine, owner, monkeypatch, attach_files=True)
    _hold(engine, "terms.pdf", PDF)
    _play(engine, owner, "attach_files", {"document": number}, monkeypatch)
    _, made = _play(engine, owner, "make_due_invoices", {"date": RUN_DAY},
                    monkeypatch, RUN_DAY)
    assert len(made["data"]["invoices"]) == 1
    inv = _invoice(engine, made["data"]["invoices"][0]["invoice"])
    assert inv["currency"] == "EUR" and inv["total"] == Decimal("100.00")
    message = _mail(engine)
    assert LINE in message["body"].split("\n"), message["body"]
    assert TOTAL in message["body"].split("\n"), message["body"]
    assert "USD" not in message["body"], message["body"]
    with engine.connect() as conn:
        parts = conn.execute(select(m.outbox_attachment).where(
            m.outbox_attachment.c.outbox_id == message["id"])).mappings().all()
    assert [p["name"] for p in parts] == ["terms.pdf"], parts

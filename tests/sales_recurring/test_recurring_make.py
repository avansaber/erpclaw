"""Recurring invoices through the door."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m


def _play(eng, owner, action, fields, monkeypatch, day="2026-11-15"):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _read(eng, owner, action, fields, monkeypatch, day="2026-11-15"):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    out = door.act(eng, action, dict(fields), owner)
    assert out["kind"] == "read", out
    return out


def _refuse(eng, owner, action, fields, monkeypatch, day="2026-11-15"):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    out = door.act(eng, action, dict(fields), owner)
    assert out["kind"] == "refusal", out
    return out


def _owner(eng):
    return door.person(eng)


def _invoice_by_number(eng, number):
    from erpclaw_sales import tables as t

    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(
            t.invoice.c.number == number)).mappings().one())


def _runs(eng, rec_number):
    from erpclaw_sales import recurring as rec

    with eng.connect() as conn:
        rid = conn.execute(select(rec.recurring.c.id).where(
            rec.recurring.c.number == rec_number)).scalar_one()
        return sorted([dict(r) for r in conn.execute(select(rec.run).where(
            rec.run.c.recurring_id == rid)).mappings()], key=lambda r: r["run_no"])


def _schedule(eng, rec_number):
    from erpclaw_sales import recurring as rec

    with eng.connect() as conn:
        return dict(conn.execute(select(rec.recurring).where(
            rec.recurring.c.number == rec_number)).mappings().one())


# --- monthly from 1 Dec ------------------------------------------------
def test_monthly_nothing_due_before_start(engine, monkeypatch):
    owner = _owner(engine)
    _, posted = _play(engine, owner, "create_recurring_invoice",
                      {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "2"}],
                       "unit": "month", "start_date": "2026-12-01"}, monkeypatch, "2026-11-15")
    number = posted["data"]["number"]
    assert number.startswith("REC-")
    out = _read(engine, owner, "list_due_invoices", {"date": "2026-11-30"}, monkeypatch, "2026-11-30")
    assert out["data"]["count"] == 0
    out = _read(engine, owner, "list_due_invoices", {"date": "2026-12-01"}, monkeypatch, "2026-12-01")
    assert out["data"]["count"] == 1
    assert out["data"]["rows"][0]["number"] == number
    assert out["data"]["rows"][0]["run_no"] == 0


def test_monthly_make_run0_submitted(engine, monkeypatch):
    owner = _owner(engine)
    _, posted = _play(engine, owner, "create_recurring_invoice",
                      {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "2"}],
                       "unit": "month", "start_date": "2026-12-01", "email": True},
                      monkeypatch, "2026-11-15")
    number = posted["data"]["number"]
    card, made = _play(engine, owner, "make_due_invoices", {"date": "2026-12-01"}, monkeypatch, "2026-12-01")
    assert len(made["data"]["invoices"]) == 1
    inv_no = made["data"]["invoices"][0]["invoice"]
    inv = _invoice_by_number(engine, inv_no)
    assert inv["posting_date"] == date(2026, 12, 1)
    assert inv["status"] == "submitted"
    assert inv["total"] == Decimal("56.00")
    assert inv["recurring_run_id"] is not None
    runs = _runs(engine, number)
    assert len(runs) == 1 and runs[0]["run_no"] == 0 and runs[0]["state"] == "made"
    assert runs[0]["invoice_id"] == inv["id"]
    with engine.connect() as conn:
        queued = conn.execute(select(m.outbox).where(m.outbox.c.slot == "send_message")).mappings().all()
    assert len(queued) == 1 and queued[0]["recipient"] == "payables@hooli.example"


# --- refusals ----------------------------------------------------------------
def test_create_refusals(engine, monkeypatch):
    owner = _owner(engine)
    out = _refuse(engine, owner, "create_recurring_invoice",
                  {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "2"}],
                   "unit": "month", "start_date": "2026-12-01",
                   "end_date": "2026-06-01", "max_count": 5}, monkeypatch)
    assert out["code"] == "end_and_count"
    out = _refuse(engine, owner, "create_recurring_invoice",
                  {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "2"}],
                   "unit": "month", "start_date": "2026-12-01", "end_date": "2026-11-01"},
                  monkeypatch)
    assert out["code"] == "end_before_start"
    out = _refuse(engine, owner, "pause_recurring_invoice", {"recurring": "REC-2026-99999"}, monkeypatch)
    assert out["code"] == "recurring_unknown"
    out = _refuse(engine, owner, "make_due_invoices", {}, monkeypatch, "2026-11-15")
    assert out["code"] == "nothing_due"


def test_email_missing_at_creation(engine, monkeypatch):
    owner = _owner(engine)
    _play(engine, owner, "add_customer", {"name": "No Mail"}, monkeypatch, "2026-11-15")
    out = _refuse(engine, owner, "create_recurring_invoice",
                  {"customer": "No Mail", "items": [{"item": "Copper Wire", "quantity": "1"}],
                   "unit": "month", "start_date": "2026-12-01", "email": True}, monkeypatch)
    assert out["code"] == "email_missing"


# --- three missed months, one card --------------------------------------
def test_three_missed_months_one_card(engine, monkeypatch):
    owner = _owner(engine)
    _, posted = _play(engine, owner, "create_recurring_invoice",
                      {"customer": "Wayne Enterprises",
                       "items": [{"item": "Circuit Board", "quantity": "1"}],
                       "unit": "month", "start_date": "2026-06-01"}, monkeypatch, "2026-11-15")
    number = posted["data"]["number"]
    out = _read(engine, owner, "list_due_invoices", {"date": "2026-08-15"}, monkeypatch, "2026-08-15")
    assert out["data"]["count"] == 3
    assert [r["run_date"] for r in out["data"]["rows"]] == ["2026-06-01", "2026-07-01", "2026-08-01"]
    _, made = _play(engine, owner, "make_due_invoices", {"date": "2026-08-15"}, monkeypatch, "2026-08-15")
    assert len(made["data"]["invoices"]) == 3
    dates = sorted(_invoice_by_number(engine, row["invoice"])["posting_date"].isoformat()
                   for row in made["data"]["invoices"])
    assert dates == ["2026-06-01", "2026-07-01", "2026-08-01"]
    assert len(_runs(engine, number)) == 3


# --- two cards, second refuses ------------------------------------------
def test_two_cards_second_refuses(engine, monkeypatch):
    owner = _owner(engine)
    _play(engine, owner, "create_recurring_invoice",
          {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}],
           "unit": "month", "start_date": "2026-10-01"}, monkeypatch, "2026-11-15")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    first = door.act(engine, "make_due_invoices", {}, owner, conversation_id="11111111-1111-1111-1111-111111111111")
    second = door.act(engine, "make_due_invoices", {}, owner, conversation_id="22222222-2222-2222-2222-222222222222")
    assert first["kind"] == "card" and second["kind"] == "card"
    ok = door.approve(engine, first["card_id"], first["digest"], owner)
    assert ok["kind"] == "posted", ok
    # the second card remakes (nothing left due) or refuses: never a duplicate
    again = door.approve(engine, second["card_id"], second["digest"], owner)
    assert again["kind"] in ("refusal", "card"), again
    if again["kind"] == "card":
        # a fresh card for nothing due refuses on propose; approving it refuses too
        final = door.approve(engine, again["card_id"], again["digest"], owner)
        assert final["kind"] == "refusal", final
        assert final["code"] == "nothing_due"
    else:
        assert again["code"] == "nothing_due"
    with engine.connect() as conn:
        from erpclaw_sales import recurring as rec
        assert len(conn.execute(select(rec.run)).mappings().all()) == 2  # Oct + Nov, once each

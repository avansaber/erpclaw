"""Locked periods, rates, lists, the due_work service, batch limits."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import call_service
from test_recurring_make import _owner, _play, _read, _refuse


def test_locked_period_moves_to_first_open(engine, monkeypatch):
    owner = _owner(engine)
    _, posted = _play(engine, owner, "create_recurring_invoice",
                      {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}],
                       "unit": "month", "start_date": "2026-01-15"}, monkeypatch, "2026-11-15")
    # lock January 2026 through its end
    _play(engine, owner, "lock_periods", {"through": "2026-01-31"}, monkeypatch, "2026-11-15")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-02-05")
    card = door.act(engine, "make_due_invoices", {"date": "2026-02-05"}, owner)
    assert card["kind"] == "card", card
    assert any("locked" in r["value"] for r in card["rows"] if r["label"] == "Dated")
    made = door.approve(engine, card["card_id"], card["digest"], owner)
    assert made["kind"] == "posted", made
    from test_recurring_make import _invoice_by_number

    inv = _invoice_by_number(engine, made["data"]["invoices"][0]["invoice"])
    assert inv["posting_date"] == date(2026, 2, 1)


def test_rate_change_keeps_schedule_rate(engine, monkeypatch):
    owner = _owner(engine)
    _, posted = _play(engine, owner, "create_recurring_invoice",
                      {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}],
                       "unit": "month", "start_date": "2026-12-01"}, monkeypatch, "2026-11-15")
    # list price changes afterwards (direct, as no change-item-price action exists yet)
    with engine.begin() as conn:
        conn.execute(m.item.update().where(m.item.c.name == "Copper Wire").values(standard_rate="99.00"))
    _, made = _play(engine, owner, "make_due_invoices", {"date": "2026-12-01"}, monkeypatch, "2026-12-01")
    assert made["data"]["invoices"][0]["total"] == "28.00"


def test_list_recurring_and_due(engine, monkeypatch):
    owner = _owner(engine)
    _play(engine, owner, "create_recurring_invoice",
          {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}],
           "unit": "month", "start_date": "2026-12-01"}, monkeypatch, "2026-11-15")
    _play(engine, owner, "create_recurring_invoice",
          {"customer": "Acme Corporation", "items": [{"item": "Circuit Board", "quantity": "2"}],
           "unit": "week", "start_date": "2026-11-20"}, monkeypatch, "2026-11-15")
    out = _read(engine, owner, "list_recurring_invoices", {}, monkeypatch)
    assert out["data"]["count"] == 2
    assert out["data"]["rows"][0]["runs_made"] == 0
    assert out["data"]["rows"][0]["next_run"] is not None
    out = _read(engine, owner, "list_recurring_invoices", {"customer": "Hooli"}, monkeypatch)
    assert out["data"]["count"] == 1
    out = _read(engine, owner, "list_due_invoices", {"date": "2026-11-25"}, monkeypatch, "2026-11-25")
    assert out["data"]["count"] == 1  # weekly Acme run 0 due 20 Nov; Hooli starts Dec


def test_due_work_service(engine, monkeypatch):
    from datetime import date as _date

    from erpclaw_core.db import read_only
    from erpclaw_core.plugins import REGISTRY
    from erpclaw_sales.recurring import DueWorkIn

    owner = _owner(engine)
    _play(engine, owner, "create_recurring_invoice",
          {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}],
           "unit": "month", "start_date": "2026-10-01"}, monkeypatch, "2026-11-15")
    assert "sales.due_work" in REGISTRY.services
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    with read_only(engine) as conn:
        ctx = company_ctx(conn)
        out = REGISTRY.services["sales.due_work"].fn(ctx, DueWorkIn(date=_date(2026, 11, 15)))
    assert out["count"] == 2  # Oct + Nov
    assert out["summary"] == "2 recurring invoices are due."
    with read_only(engine) as conn:
        ctx = company_ctx(conn)
        out = REGISTRY.services["sales.due_work"].fn(ctx, DueWorkIn(date=_date(2026, 9, 1)))
    assert out == {"count": 0, "summary": "No recurring invoices are due."}


def test_batch_caps_at_20_with_second_card(engine, monkeypatch):
    owner = _owner(engine)
    # 21 daily runs due: one schedule, daily from 1 Oct, due 21 Oct
    _play(engine, owner, "create_recurring_invoice",
          {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}],
           "unit": "day", "start_date": "2026-10-01"}, monkeypatch, "2026-11-15")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-10-21")
    card = door.act(engine, "make_due_invoices", {"date": "2026-10-21"}, owner)
    assert card["kind"] == "card", card
    assert any("more" in w for w in card["warnings"])
    made = door.approve(engine, card["card_id"], card["digest"], owner)
    assert made["kind"] == "posted", made
    assert len(made["data"]["invoices"]) == 20
    assert made["data"]["left"] == 1
    _, made2 = _play(engine, owner, "make_due_invoices", {"date": "2026-10-21"}, monkeypatch, "2026-10-21")
    assert len(made2["data"]["invoices"]) == 1


def test_filtered_too_many_refuses(engine, monkeypatch):
    owner = _owner(engine)
    _, posted = _play(engine, owner, "create_recurring_invoice",
                      {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}],
                       "unit": "day", "start_date": "2026-10-01"}, monkeypatch, "2026-11-15")
    number = posted["data"]["number"]
    out = _refuse(engine, owner, "make_due_invoices",
                  {"date": "2026-10-25", "schedules": [number]}, monkeypatch, "2026-10-25")
    assert out["code"] == "too_many_invoices"

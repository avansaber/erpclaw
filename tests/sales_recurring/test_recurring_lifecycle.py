"""Ends, pause/resume, skip, change, from_invoice, drafts."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import door
from test_recurring_make import _owner, _play, _read, _refuse, _runs, _schedule


def test_end_date_inclusive_then_ended(engine, monkeypatch):
    owner = _owner(engine)
    _, posted = _play(engine, owner, "create_recurring_invoice",
                      {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}],
                       "unit": "month", "start_date": "2026-01-01", "end_date": "2026-03-01"},
                      monkeypatch, "2026-11-15")
    number = posted["data"]["number"]
    _, made = _play(engine, owner, "make_due_invoices", {"date": "2026-04-01"}, monkeypatch, "2026-04-01")
    assert len(made["data"]["invoices"]) == 3
    assert _schedule(engine, number)["state"] == "ended"
    out = _read(engine, owner, "list_due_invoices", {"date": "2026-05-01"}, monkeypatch, "2026-05-01")
    assert out["data"]["count"] == 0


def test_end_after_count(engine, monkeypatch):
    owner = _owner(engine)
    _, posted = _play(engine, owner, "create_recurring_invoice",
                      {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}],
                       "unit": "week", "start_date": "2026-10-01", "max_count": 2},
                      monkeypatch, "2026-11-15")
    number = posted["data"]["number"]
    _, made = _play(engine, owner, "make_due_invoices", {"date": "2026-10-20"}, monkeypatch, "2026-10-20")
    assert len(made["data"]["invoices"]) == 2
    assert _schedule(engine, number)["state"] == "ended"


def test_pause_resume_skips_past(engine, monkeypatch):
    owner = _owner(engine)
    _, posted = _play(engine, owner, "create_recurring_invoice",
                      {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}],
                       "unit": "month", "start_date": "2026-01-01"}, monkeypatch, "2026-01-02")
    number = posted["data"]["number"]
    _play(engine, owner, "make_due_invoices", {"date": "2026-01-02"}, monkeypatch, "2026-01-02")
    _play(engine, owner, "pause_recurring_invoice", {"recurring": number}, monkeypatch, "2026-01-05")
    out = _read(engine, owner, "list_due_invoices", {"date": "2026-02-15"}, monkeypatch, "2026-02-15")
    assert out["data"]["count"] == 0
    _, resumed = _play(engine, owner, "resume_recurring_invoice", {"recurring": number},
                       monkeypatch, "2026-02-20")
    assert resumed["data"]["skipped"] == 1
    runs = _runs(engine, number)
    assert [(r["run_no"], r["run_date"], r["state"]) for r in runs] == [
        (0, date(2026, 1, 1), "made"), (1, date(2026, 2, 1), "skipped")]
    out = _read(engine, owner, "list_due_invoices", {"date": "2026-03-01"}, monkeypatch, "2026-03-01")
    assert [(r["run_no"], r["run_date"]) for r in out["data"]["rows"]] == [(2, "2026-03-01")]


def test_pause_resume_refusals(engine, monkeypatch):
    owner = _owner(engine)
    _, posted = _play(engine, owner, "create_recurring_invoice",
                      {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}],
                       "unit": "month", "start_date": "2026-12-01"}, monkeypatch, "2026-11-15")
    number = posted["data"]["number"]
    out = _refuse(engine, owner, "resume_recurring_invoice", {"recurring": number}, monkeypatch)
    assert out["code"] == "recurring_not_active"
    _play(engine, owner, "pause_recurring_invoice", {"recurring": number}, monkeypatch, "2026-11-15")
    out = _refuse(engine, owner, "pause_recurring_invoice", {"recurring": number}, monkeypatch)
    assert out["code"] == "recurring_not_active"
    _play(engine, owner, "end_recurring_invoice", {"recurring": number}, monkeypatch, "2026-11-15")
    out = _refuse(engine, owner, "end_recurring_invoice", {"recurring": number}, monkeypatch)
    assert out["code"] == "recurring_not_active"


def test_skip_run(engine, monkeypatch):
    owner = _owner(engine)
    _, posted = _play(engine, owner, "create_recurring_invoice",
                      {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}],
                       "unit": "month", "start_date": "2026-12-01"}, monkeypatch, "2026-11-15")
    number = posted["data"]["number"]
    _play(engine, owner, "skip_recurring_run", {"recurring": number, "run_date": "2026-12-01"},
          monkeypatch, "2026-11-20")
    out = _read(engine, owner, "list_due_invoices", {"date": "2026-12-01"}, monkeypatch, "2026-12-01")
    assert out["data"]["count"] == 0
    out = _refuse(engine, owner, "skip_recurring_run",
                  {"recurring": number, "run_date": "2026-12-01"}, monkeypatch, "2026-11-20")
    assert out["code"] == "run_not_due"
    out = _refuse(engine, owner, "skip_recurring_run",
                  {"recurring": number, "run_date": "2026-12-15"}, monkeypatch, "2026-11-20")
    assert out["code"] == "run_not_due"


def test_change_lines_and_end(engine, monkeypatch):
    owner = _owner(engine)
    _, posted = _play(engine, owner, "create_recurring_invoice",
                      {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}],
                       "unit": "month", "start_date": "2026-12-01"}, monkeypatch, "2026-11-15")
    number = posted["data"]["number"]
    card, _ = _play(engine, owner, "change_recurring_invoice",
                    {"recurring": number,
                     "items": [{"item": "Circuit Board", "quantity": "2"}],
                     "end_date": "2027-02-01"}, monkeypatch, "2026-11-15")
    sched = _schedule(engine, number)
    assert sched["end_date"] == date(2027, 2, 1)
    assert any("Circuit Board" in r["value"] for r in card["rows"] if r["label"] == "Item")


def test_from_invoice_then_credit_keeps_schedule(engine, monkeypatch):
    owner = _owner(engine)
    _, inv = _play(engine, owner, "create_invoice",
                   {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "3"}]},
                   monkeypatch, "2026-11-10")
    inv_no = inv["data"]["number"]
    _, posted = _play(engine, owner, "create_recurring_invoice",
                      {"from_invoice": inv_no, "unit": "month", "start_date": "2026-12-01"},
                      monkeypatch, "2026-11-15")
    number = posted["data"]["number"]
    assert "84.00" in posted["text"]  # 3 x 28.00 copied
    _play(engine, owner, "create_credit_note", {"invoice": inv_no, "everything": True},
          monkeypatch, "2026-11-16")
    _, made = _play(engine, owner, "make_due_invoices", {"date": "2026-12-01"}, monkeypatch, "2026-12-01")
    assert len(made["data"]["invoices"]) == 1
    assert made["data"]["invoices"][0]["total"] == "84.00"


def test_draft_option_makes_draft_no_email(engine, monkeypatch):
    owner = _owner(engine)
    _, posted = _play(engine, owner, "create_recurring_invoice",
                      {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}],
                       "unit": "month", "start_date": "2026-12-01", "submit": False, "email": True},
                      monkeypatch, "2026-11-15")
    _, made = _play(engine, owner, "make_due_invoices", {"date": "2026-12-01"}, monkeypatch, "2026-12-01")
    from test_recurring_make import _invoice_by_number
    from erpclaw_core import models as m

    inv = _invoice_by_number(engine, made["data"]["invoices"][0]["invoice"])
    assert inv["status"] == "draft"
    with engine.connect() as conn:
        assert conn.execute(select(m.outbox)).mappings().all() == []


def test_no_address_makes_invoice_without_email(engine, monkeypatch):
    owner = _owner(engine)
    _, posted2 = _play(engine, owner, "create_recurring_invoice",
                       {"customer": "Acme Corporation",
                        "items": [{"item": "Copper Wire", "quantity": "1"}],
                        "unit": "month", "start_date": "2026-12-01", "email": True},
                       monkeypatch, "2026-11-16")
    # the customer's email removed after the schedule was made
    from erpclaw_core import models as m

    with engine.begin() as conn:
        conn.execute(m.party.update().where(m.party.c.name == "Acme Corporation").values(email=None))
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-01")
    card = door.act(engine, "make_due_invoices", {"date": "2026-12-01"}, owner)
    assert card["kind"] == "card", card
    assert any("email: no address" in r["value"] for r in card["rows"] if r["label"] == "Invoice")
    assert any("no email address" in w for w in card["warnings"])
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    with engine.connect() as conn:
        assert conn.execute(select(m.outbox)).mappings().all() == []

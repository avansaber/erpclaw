"""Due reminders, the steps and the edge cases."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from test_reminders_plan import _owner, _play, _read, _refuse

SEED_CUSTOMERS = ["Acme Corporation", "Wayne Enterprises", "Pied Piper", "Hooli", "Initech"]


def _quiet_seed(eng, owner, monkeypatch):
    """Stop reminders for the seed's customers, so the counts below are the
    test's own invoices only."""
    for name in SEED_CUSTOMERS:
        _play(eng, owner, "stop_reminders", {"customer": name}, monkeypatch, "2026-11-15")


def _invoice(eng, owner, monkeypatch, customer, day, quantity="2", rate="28.00", item="Copper Wire"):
    _, posted = _play(eng, owner, "create_invoice",
                      {"customer": customer,
                       "items": [{"item": item, "quantity": quantity, "rate": rate}]},
                      monkeypatch, day)
    return posted["data"]["number"]


def _reminders(eng):
    from erpclaw_sales import reminders as rem

    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(rem.reminder)).mappings()]


def _outbox(eng):
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(m.outbox).order_by(m.outbox.c.created_at)).mappings()]


# --- plan +3, +7, +14; due 1 Dec ---------------------------------------
def test_first_step_due_on_day_3(engine, monkeypatch):
    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    _play(engine, owner, "add_customer", {"name": "Reminder Test", "email": "pay@test.example"},
          monkeypatch, "2026-11-01")
    number = _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01")
    _play(engine, owner, "set_reminder_plan", {"steps": [3, 7, 14]}, monkeypatch, "2026-11-01")
    out = _read(engine, owner, "list_due_reminders", {"date": "2026-12-03"}, monkeypatch, "2026-12-03")
    assert out["data"]["count"] == 0
    assert out["data"]["cannot"] == []
    out = _read(engine, owner, "list_due_reminders", {"date": "2026-12-04"}, monkeypatch, "2026-12-04")
    assert out["data"]["count"] == 1
    row = out["data"]["rows"][0]
    assert row["invoice"] == number and row["step_days"] == 3 and row["days_late"] == 3
    assert row["total"] == "56.00" and row["paid"] == "0.00" and row["outstanding"] == "56.00"
    assert row["to"] == "pay@test.example"
    card, posted = _play(engine, owner, "send_due_reminders", {"date": "2026-12-04"},
                         monkeypatch, "2026-12-04")
    assert card["title"] == "Send due payment reminders"
    assert posted["data"]["left"] == 0 and posted["data"]["cannot"] == 0
    assert len(posted["data"]["reminders"]) == 1
    queued = _outbox(engine)
    assert len(queued) == 1
    assert queued[0]["recipient"] == "pay@test.example"
    assert queued[0]["subject"] == f"Reminder: invoice {number} from Stark Manufacturing"
    assert "Invoice {0} was due on 1 Dec 2026.".format(number) in queued[0]["body"]
    assert "Total: 56.00. Paid: 0.00. Still to pay: 56.00 USD." in queued[0]["body"]
    rows = _reminders(engine)
    assert len(rows) == 1 and rows[0]["step_days"] == 3 and rows[0]["state"] == "sent"
    assert rows[0]["outbox_id"] == queued[0]["id"]


def test_card_shows_each_reminder_with_its_text(engine, monkeypatch):
    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    _play(engine, owner, "add_customer", {"name": "Reminder Test", "email": "pay@test.example"},
          monkeypatch, "2026-11-01")
    number = _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01")
    _play(engine, owner, "set_reminder_plan", {"steps": [3, 7, 14]}, monkeypatch, "2026-11-01")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-04")
    card = door.act(engine, "send_due_reminders", {"date": "2026-12-04"}, owner)
    assert card["kind"] == "card", card
    by_label = {}
    for row in card["rows"]:
        by_label.setdefault(row["label"], []).append(row)
    assert [r["value"] for r in by_label["Due on or before"]] == ["4 Dec 2026"]
    reminder = by_label["Reminder"][0]
    assert number in reminder["value"] and "pay@test.example" in reminder["value"]
    assert "3 days late" in reminder["value"] and "56.00" in reminder["value"]
    assert reminder["amounts"] == ["56.00", "0.00", "56.00"]
    assert by_label["Subject"] and by_label["Subject"][0]["value"].startswith("Reminder: invoice ")
    assert "was due on 1 Dec 2026" in by_label["Message"][0]["value"]
    assert [b["text"] for b in card["books"]] == ["Nothing is posted."]


# --- the later steps, then nothing --------------------------------------
def test_later_steps_then_nothing(engine, monkeypatch):
    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    _play(engine, owner, "add_customer", {"name": "Reminder Test", "email": "pay@test.example"},
          monkeypatch, "2026-11-01")
    number = _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01")
    _play(engine, owner, "set_reminder_plan", {"steps": [3, 7, 14]}, monkeypatch, "2026-11-01")
    _play(engine, owner, "send_due_reminders", {"date": "2026-12-04"}, monkeypatch, "2026-12-04")
    out = _read(engine, owner, "list_due_reminders", {"date": "2026-12-07"}, monkeypatch, "2026-12-07")
    assert out["data"]["count"] == 0  # step +7 due on 8 Dec (7 days late)
    out = _read(engine, owner, "list_due_reminders", {"date": "2026-12-08"}, monkeypatch, "2026-12-08")
    assert [r["step_days"] for r in out["data"]["rows"] if r["invoice"] == number] == [7]
    _play(engine, owner, "send_due_reminders", {"date": "2026-12-08"}, monkeypatch, "2026-12-08")
    out = _read(engine, owner, "list_due_reminders", {"date": "2026-12-15"}, monkeypatch, "2026-12-15")
    assert [r["step_days"] for r in out["data"]["rows"] if r["invoice"] == number] == [14]
    _play(engine, owner, "send_due_reminders", {"date": "2026-12-15"}, monkeypatch, "2026-12-15")
    out = _read(engine, owner, "list_due_reminders", {"date": "2026-12-30"}, monkeypatch, "2026-12-30")
    assert out["data"]["count"] == 0
    assert len(_outbox(engine)) == 3


# --- skipped days: the highest due step only -----------------------------
def test_skipped_days_send_highest_only(engine, monkeypatch):
    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    _play(engine, owner, "add_customer", {"name": "Reminder Test", "email": "pay@test.example"},
          monkeypatch, "2026-11-01")
    _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01")
    _play(engine, owner, "set_reminder_plan", {"steps": [3, 7, 14]}, monkeypatch, "2026-11-01")
    out = _read(engine, owner, "list_due_reminders", {"date": "2026-12-20"}, monkeypatch, "2026-12-20")
    assert out["data"]["count"] == 1
    assert out["data"]["rows"][0]["step_days"] == 14
    assert out["data"]["rows"][0]["days_late"] == 19
    _, posted = _play(engine, owner, "send_due_reminders", {"date": "2026-12-20"},
                      monkeypatch, "2026-12-20")
    assert len(posted["data"]["reminders"]) == 1
    assert len(_outbox(engine)) == 1  # one mail, not three
    rows = sorted(_reminders(engine), key=lambda r: r["step_days"])
    assert [(r["step_days"], r["state"]) for r in rows] == [(3, "skipped"), (7, "skipped"), (14, "sent")]
    out = _read(engine, owner, "list_due_reminders", {"date": "2026-12-21"}, monkeypatch, "2026-12-21")
    assert out["data"]["count"] == 0


# --- partly paid ---------------------------------------------------------
def test_partly_paid_shows_still_to_pay(engine, monkeypatch):
    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    _play(engine, owner, "add_customer", {"name": "Reminder Test", "email": "pay@test.example"},
          monkeypatch, "2026-11-01")
    number = _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01",
                      quantity="4", rate="25.00")
    _play(engine, owner, "record_payment",
          {"customer": "Reminder Test", "amount": "60.00", "invoice": number}, monkeypatch, "2026-11-20")
    _play(engine, owner, "set_reminder_plan", {"steps": [3]}, monkeypatch, "2026-11-20")
    out = _read(engine, owner, "list_due_reminders", {"date": "2026-12-04"}, monkeypatch, "2026-12-04")
    assert out["data"]["rows"][0]["paid"] == "60.00"
    assert out["data"]["rows"][0]["outstanding"] == "40.00"
    _play(engine, owner, "send_due_reminders", {"date": "2026-12-04"}, monkeypatch, "2026-12-04")
    assert "Total: 100.00. Paid: 60.00. Still to pay: 40.00 USD." in _outbox(engine)[0]["body"]


# --- no email address ----------------------------------------------------
def test_no_email_cannot_remind_then_due(engine, monkeypatch):
    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    _play(engine, owner, "add_customer", {"name": "No Mail"}, monkeypatch, "2026-11-01")
    number = _invoice(engine, owner, monkeypatch, "No Mail", "2026-11-01")
    _play(engine, owner, "set_reminder_plan", {"steps": [3]}, monkeypatch, "2026-11-01")
    out = _read(engine, owner, "list_due_reminders", {"date": "2026-12-04"}, monkeypatch, "2026-12-04")
    assert out["data"]["count"] == 0
    assert out["data"]["cannot"] == [{"invoice": number, "customer": "No Mail",
                                      "reason": "no email address"}]
    assert "Cannot remind: 1." in out["text"]
    assert _reminders(engine) == []  # no record for the cannot list
    _play(engine, owner, "change_customer", {"customer": "No Mail", "email": "now@test.example"},
          monkeypatch, "2026-12-04")
    out = _read(engine, owner, "list_due_reminders", {"date": "2026-12-04"}, monkeypatch, "2026-12-04")
    assert out["data"]["count"] == 1
    assert out["data"]["rows"][0]["to"] == "now@test.example"


# --- a before-due step ----------------------------------------------------
def test_before_due_step_says_is_due_on(engine, monkeypatch):
    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    _play(engine, owner, "add_customer", {"name": "Reminder Test", "email": "pay@test.example"},
          monkeypatch, "2026-11-10")
    number = _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-10")  # due 10 Dec
    _play(engine, owner, "set_reminder_plan", {"steps": [-3]}, monkeypatch, "2026-11-10")
    out = _read(engine, owner, "list_due_reminders", {"date": "2026-12-06"}, monkeypatch, "2026-12-06")
    assert out["data"]["count"] == 0
    out = _read(engine, owner, "list_due_reminders", {"date": "2026-12-07"}, monkeypatch, "2026-12-07")
    assert out["data"]["count"] == 1
    assert out["data"]["rows"][0]["step_days"] == -3
    assert out["data"]["rows"][0]["days_late"] == -3
    _play(engine, owner, "send_due_reminders", {"date": "2026-12-07"}, monkeypatch, "2026-12-07")
    body = _outbox(engine)[0]["body"]
    assert "Invoice {0} is due on 10 Dec 2026.".format(number) in body


# --- one mail for each invoice ----------------------------------------------
def test_two_invoices_two_mails(engine, monkeypatch):
    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    _play(engine, owner, "add_customer", {"name": "Reminder Test", "email": "pay@test.example"},
          monkeypatch, "2026-11-01")
    first = _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01")
    second = _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-02")
    _play(engine, owner, "set_reminder_plan", {"steps": [3]}, monkeypatch, "2026-11-02")
    _, posted = _play(engine, owner, "send_due_reminders", {"date": "2026-12-05"},
                      monkeypatch, "2026-12-05")
    assert sorted(r["invoice"] for r in posted["data"]["reminders"]) == sorted([first, second])
    queued = _outbox(engine)
    assert len(queued) == 2
    assert first in queued[0]["subject"] and second in queued[1]["subject"]


# --- a recurring invoice gets reminders --------------------------------------
def test_recurring_invoice_gets_reminders(engine, monkeypatch):
    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    _play(engine, owner, "add_customer", {"name": "Reminder Test", "email": "pay@test.example"},
          monkeypatch, "2026-10-01")
    _play(engine, owner, "create_recurring_invoice",
          {"customer": "Reminder Test", "items": [{"item": "Copper Wire", "quantity": "1"}],
           "unit": "month", "start_date": "2026-10-01"}, monkeypatch, "2026-10-01")
    _, made = _play(engine, owner, "make_due_invoices", {"date": "2026-10-01"}, monkeypatch, "2026-10-01")
    number = made["data"]["invoices"][0]["invoice"]
    _play(engine, owner, "set_reminder_plan", {"steps": [3]}, monkeypatch, "2026-10-01")
    out = _read(engine, owner, "list_due_reminders", {"date": "2026-11-03"}, monkeypatch, "2026-11-03")
    assert [r["invoice"] for r in out["data"]["rows"]] == [number]  # due 31 Oct, 3 days late


# --- the read -------------------------------------------------------------------
def test_list_amounts_and_data(engine, monkeypatch):
    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    _play(engine, owner, "add_customer", {"name": "Reminder Test", "email": "pay@test.example"},
          monkeypatch, "2026-11-01")
    number = _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01")
    _play(engine, owner, "set_reminder_plan", {"steps": [3]}, monkeypatch, "2026-11-01")
    out = _read(engine, owner, "list_due_reminders", {"date": "2026-12-04"}, monkeypatch, "2026-12-04")
    assert out["data"]["steps"] == [3]
    assert out["data"]["date"] == "2026-12-04"
    assert out["amounts"] == [{"what": "total", "of": number, "value": "56.00", "currency": "USD"},
                              {"what": "paid", "of": number, "value": "0.00", "currency": "USD"},
                              {"what": "outstanding", "of": number, "value": "56.00", "currency": "USD"}]
    assert "total 56.00 USD, paid 0.00, still to pay 56.00 USD" in out["text"]

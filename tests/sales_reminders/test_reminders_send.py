"""Sending, paid and credited invoices, stops, duplicates, the batch."""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.plugins import uninstall_plugin
from test_reminders_due import _invoice, _outbox, _quiet_seed, _reminders
from test_reminders_plan import _owner, _play, _read, _refuse


def _setup(eng, owner, monkeypatch, day="2026-11-01", customer="Reminder Test"):
    _quiet_seed(eng, owner, monkeypatch)
    _play(eng, owner, "add_customer", {"name": customer, "email": "pay@test.example"},
          monkeypatch, day)
    _play(eng, owner, "set_reminder_plan", {"steps": [3, 7, 14]}, monkeypatch, day)


# --- paid in full before the reminder day ----------------------------------
def test_paid_before_the_day_gets_nothing(engine, monkeypatch):
    owner = _owner(engine)
    _setup(engine, owner, monkeypatch)
    number = _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01")
    _play(engine, owner, "record_payment",
          {"customer": "Reminder Test", "amount": "56.00", "invoice": number}, monkeypatch, "2026-12-05")
    out = _read(engine, owner, "list_due_reminders", {"date": "2026-12-08"}, monkeypatch, "2026-12-08")
    assert out["data"]["count"] == 0
    out = _refuse(engine, owner, "send_due_reminders", {"date": "2026-12-08"}, monkeypatch, "2026-12-08")
    assert out["code"] == "nothing_due"


# --- paid after the card was made -------------------------------------------
def test_paid_after_card_remakes_without_it(engine, monkeypatch):
    owner = _owner(engine)
    _setup(engine, owner, monkeypatch)
    first = _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01")
    second = _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-04")
    card = door.act(engine, "send_due_reminders", {"date": "2026-12-04"}, owner)
    assert card["kind"] == "card", card
    assert len([r for r in card["rows"] if r["label"] == "Reminder"]) == 2
    _play(engine, owner, "record_payment",
          {"customer": "Reminder Test", "amount": "56.00", "invoice": first}, monkeypatch, "2026-12-04")
    fresh = door.approve(engine, card["card_id"], card["digest"], owner)
    assert fresh["kind"] == "card", fresh
    assert fresh["replaces"] is True
    reminders = [r for r in fresh["rows"] if r["label"] == "Reminder"]
    assert len(reminders) == 1 and second in reminders[0]["value"]
    posted = door.approve(engine, fresh["card_id"], fresh["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert [r["invoice"] for r in posted["data"]["reminders"]] == [second]
    assert len(_outbox(engine)) == 1


def test_paid_all_after_card_refuses(engine, monkeypatch):
    owner = _owner(engine)
    _setup(engine, owner, monkeypatch)
    number = _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-04")
    card = door.act(engine, "send_due_reminders", {"date": "2026-12-04"}, owner)
    assert card["kind"] == "card", card
    _play(engine, owner, "record_payment",
          {"customer": "Reminder Test", "amount": "56.00", "invoice": number}, monkeypatch, "2026-12-04")
    out = door.approve(engine, card["card_id"], card["digest"], owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "nothing_due"
    assert _outbox(engine) == []


# --- credit notes end it, a reversal reopens it -----------------------------
def test_credited_in_full_gets_nothing(engine, monkeypatch):
    owner = _owner(engine)
    _setup(engine, owner, monkeypatch)
    number = _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01")
    _play(engine, owner, "create_credit_note", {"invoice": number, "everything": True},
          monkeypatch, "2026-12-02")
    out = _read(engine, owner, "list_due_reminders", {"date": "2026-12-08"}, monkeypatch, "2026-12-08")
    assert out["data"]["count"] == 0


def test_reversed_payment_continues_at_next_step(engine, monkeypatch):
    owner = _owner(engine)
    _setup(engine, owner, monkeypatch)
    number = _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01")
    _play(engine, owner, "send_due_reminders", {"date": "2026-12-04"}, monkeypatch, "2026-12-04")
    _, paid = _play(engine, owner, "record_payment",
                    {"customer": "Reminder Test", "amount": "56.00", "invoice": number},
                    monkeypatch, "2026-12-05")
    _play(engine, owner, "reverse_payment", {"payment": paid["data"]["number"]}, monkeypatch, "2026-12-06")
    out = _read(engine, owner, "list_due_reminders", {"date": "2026-12-08"}, monkeypatch, "2026-12-08")
    assert out["data"]["count"] == 1
    assert out["data"]["rows"][0]["step_days"] == 7  # step +3 stays sent, never again


# --- stops -------------------------------------------------------------------
def test_stop_hides_resume_continues(engine, monkeypatch):
    owner = _owner(engine)
    _setup(engine, owner, monkeypatch)
    number = _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01")
    _play(engine, owner, "stop_reminders", {"customer": "Reminder Test"}, monkeypatch, "2026-12-02")
    out = _read(engine, owner, "list_due_reminders", {"date": "2026-12-20"}, monkeypatch, "2026-12-20")
    assert out["data"]["count"] == 0
    _play(engine, owner, "resume_reminders", {"customer": "Reminder Test"}, monkeypatch, "2026-12-20")
    out = _read(engine, owner, "list_due_reminders", {"date": "2026-12-20"}, monkeypatch, "2026-12-20")
    assert [r["step_days"] for r in out["data"]["rows"] if r["invoice"] == number] == [14]
    _, posted = _play(engine, owner, "send_due_reminders", {"date": "2026-12-20"},
                      monkeypatch, "2026-12-20")
    assert posted["data"]["reminders"][0]["step_days"] == 14
    assert sorted((r["step_days"], r["state"]) for r in _reminders(engine)) == [
        (3, "skipped"), (7, "skipped"), (14, "sent")]


def test_invoice_stop_leaves_other_invoices(engine, monkeypatch):
    owner = _owner(engine)
    _setup(engine, owner, monkeypatch)
    first = _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01")
    second = _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01")
    _play(engine, owner, "stop_reminders", {"invoice": first}, monkeypatch, "2026-12-02")
    out = _read(engine, owner, "list_due_reminders", {"date": "2026-12-04"}, monkeypatch, "2026-12-04")
    assert [r["invoice"] for r in out["data"]["rows"]] == [second]


# --- two cards: the second approval refuses ----------------------------------
def test_two_cards_second_approval_refuses(engine, monkeypatch):
    owner = _owner(engine)
    _setup(engine, owner, monkeypatch)
    _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-04")
    first = door.act(engine, "send_due_reminders", {"date": "2026-12-04"}, owner,
                     conversation_id="11111111-1111-1111-1111-111111111111")
    second = door.act(engine, "send_due_reminders", {"date": "2026-12-04"}, owner,
                      conversation_id="22222222-2222-2222-2222-222222222222")
    assert first["kind"] == "card" and second["kind"] == "card"
    ok = door.approve(engine, first["card_id"], first["digest"], owner)
    assert ok["kind"] == "posted", ok
    again = door.approve(engine, second["card_id"], second["digest"], owner)
    assert again["kind"] in ("refusal", "card"), again
    if again["kind"] == "card":
        final = door.approve(engine, again["card_id"], again["digest"], owner)
        assert final["kind"] == "refusal", final
        assert final["code"] == "nothing_due"
    else:
        assert again["code"] == "nothing_due"
    assert len(_outbox(engine)) == 1  # never a duplicate


# --- 25 due reminders: two cards ----------------------------------------------
def test_25_due_make_two_cards(engine, monkeypatch):
    owner = _owner(engine)
    _setup(engine, owner, monkeypatch)
    for _ in range(25):
        _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-04")
    card = door.act(engine, "send_due_reminders", {"date": "2026-12-04"}, owner)
    assert card["kind"] == "card", card
    assert len([r for r in card["rows"] if r["label"] == "Reminder"]) == 20
    assert any("more" in w for w in card["warnings"])
    made = door.approve(engine, card["card_id"], card["digest"], owner)
    assert made["kind"] == "posted", made
    assert len(made["data"]["reminders"]) == 20
    assert made["data"]["left"] == 5
    _, made2 = _play(engine, owner, "send_due_reminders", {"date": "2026-12-04"},
                     monkeypatch, "2026-12-04")
    assert len(made2["data"]["reminders"]) == 5
    assert len(_outbox(engine)) == 25


def test_filtered_too_many_refuses(engine, monkeypatch):
    owner = _owner(engine)
    _setup(engine, owner, monkeypatch)
    numbers = [_invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01") for _ in range(21)]
    out = _refuse(engine, owner, "send_due_reminders", {"date": "2026-12-04", "invoices": numbers},
                  monkeypatch, "2026-12-04")
    assert out["code"] == "too_many_reminders"


# --- plan off ------------------------------------------------------------------
def test_plan_off_refuses(engine, monkeypatch):
    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    _play(engine, owner, "add_customer", {"name": "Reminder Test", "email": "pay@test.example"},
          monkeypatch, "2026-11-01")
    _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01")
    out = _refuse(engine, owner, "send_due_reminders", {"date": "2026-12-04"}, monkeypatch, "2026-12-04")
    assert out["code"] == "reminders_off"
    assert out["next_action"] == "set_reminder_plan"


# --- send_payment_reminder --------------------------------------------------------------
def test_send_one_now_outside_the_plan(engine, monkeypatch):
    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)  # no plan: the plan is off
    _play(engine, owner, "add_customer", {"name": "Reminder Test", "email": "pay@test.example"},
          monkeypatch, "2026-11-20")
    number = _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-20")  # due 20 Dec
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-25")
    card = door.act(engine, "send_payment_reminder", {"invoice": number}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Send a payment reminder"
    by_label = {}
    for row in card["rows"]:
        by_label.setdefault(row["label"], []).append(row)
    assert [r["value"] for r in by_label["To"]] == ["pay@test.example"]
    assert by_label["Email subject"][0]["value"] == f"Reminder: invoice {number} from Stark Manufacturing"
    assert "is due on 20 Dec 2026" in "\n".join(r["value"] for r in by_label["Email body"])
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"].startswith(f"Sent a payment reminder for {number} to pay@test.example")
    assert posted["data"] == {"number": number, "to": "pay@test.example"}
    rows = _reminders(engine)
    assert len(rows) == 1 and rows[0]["step_days"] is None and rows[0]["state"] == "sent"
    assert len(_outbox(engine)) == 1


def test_send_one_refusals(engine, monkeypatch):
    owner = _owner(engine)
    _setup(engine, owner, monkeypatch)
    number = _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01")
    _, draft = _play(engine, owner, "create_invoice",
                     {"customer": "Reminder Test", "items": [{"item": "Copper Wire", "quantity": "1"}],
                      "submit": False}, monkeypatch, "2026-11-01")
    out = _refuse(engine, owner, "send_payment_reminder", {"invoice": draft["data"]["number"]},
                  monkeypatch, "2026-12-04")
    assert out["code"] == "invoice_not_open"
    _play(engine, owner, "record_payment",
          {"customer": "Reminder Test", "amount": "56.00", "invoice": number}, monkeypatch, "2026-12-02")
    out = _refuse(engine, owner, "send_payment_reminder", {"invoice": number}, monkeypatch, "2026-12-04")
    assert out["code"] == "invoice_not_open"
    other = _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01")
    _play(engine, owner, "stop_reminders", {"invoice": other}, monkeypatch, "2026-12-02")
    out = _refuse(engine, owner, "send_payment_reminder", {"invoice": other}, monkeypatch, "2026-12-04")
    assert out["code"] == "reminder_stopped"
    _play(engine, owner, "add_customer", {"name": "No Mail"}, monkeypatch, "2026-11-01")
    silent = _invoice(engine, owner, monkeypatch, "No Mail", "2026-11-01")
    out = _refuse(engine, owner, "send_payment_reminder", {"invoice": silent}, monkeypatch, "2026-12-04")
    assert out["code"] == "email_missing"


def test_send_one_after_last_step(engine, monkeypatch):
    owner = _owner(engine)
    _setup(engine, owner, monkeypatch)
    number = _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01")
    _play(engine, owner, "send_due_reminders", {"date": "2026-12-20"}, monkeypatch, "2026-12-20")
    out = _read(engine, owner, "list_due_reminders", {"date": "2026-12-30"}, monkeypatch, "2026-12-30")
    assert out["data"]["count"] == 0  # last step done: no more automatic reminders
    _, posted = _play(engine, owner, "send_payment_reminder", {"invoice": number},
                      monkeypatch, "2026-12-30")
    assert posted["data"]["number"] == number


# --- mail setup ---------------------------------------------------------------------------
def test_no_mail_setup_refuses(engine, monkeypatch):
    owner = _owner(engine)
    _setup(engine, owner, monkeypatch)
    _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01")
    with engine.begin() as conn:
        uninstall_plugin(conn, "email_folder")
    out = _refuse(engine, owner, "send_due_reminders", {"date": "2026-12-04"}, monkeypatch, "2026-12-04")
    assert out["code"] == "email_not_set_up"


# --- the email changes between card and approval ----------------------------------------
def test_changed_email_remakes_the_card(engine, monkeypatch):
    owner = _owner(engine)
    _setup(engine, owner, monkeypatch)
    _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-04")
    card = door.act(engine, "send_due_reminders", {"date": "2026-12-04"}, owner)
    assert card["kind"] == "card", card
    _play(engine, owner, "change_customer",
          {"customer": "Reminder Test", "email": "new@test.example"}, monkeypatch, "2026-12-04")
    fresh = door.approve(engine, card["card_id"], card["digest"], owner)
    assert fresh["kind"] == "card", fresh
    assert fresh["replaces"] is True
    assert "new@test.example" in [r for r in fresh["rows"] if r["label"] == "Reminder"][0]["value"]
    posted = door.approve(engine, fresh["card_id"], fresh["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _outbox(engine)[0]["recipient"] == "new@test.example"


# --- the plan changes: records stay ------------------------------------------------------
def test_removed_step_never_sends(engine, monkeypatch):
    owner = _owner(engine)
    _setup(engine, owner, monkeypatch)
    number = _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01")
    _play(engine, owner, "send_due_reminders", {"date": "2026-12-04"}, monkeypatch, "2026-12-04")
    _play(engine, owner, "set_reminder_plan", {"steps": [14]}, monkeypatch, "2026-12-05")
    out = _read(engine, owner, "list_due_reminders", {"date": "2026-12-08"}, monkeypatch, "2026-12-08")
    assert out["data"]["count"] == 0  # step +7 is gone from the plan
    out = _read(engine, owner, "list_due_reminders", {"date": "2026-12-15"}, monkeypatch, "2026-12-15")
    assert [r["step_days"] for r in out["data"]["rows"] if r["invoice"] == number] == [14]

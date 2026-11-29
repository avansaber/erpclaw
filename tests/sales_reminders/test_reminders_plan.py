"""The reminder plan and the stops through the door."""
from __future__ import annotations

from erpclaw_core import door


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


def _rows_by_label(card):
    out = {}
    for row in card["rows"]:
        out.setdefault(row["label"], []).append(row)
    return out


# --- set_reminder_plan -------------------------------------------------------
def test_set_plan_cards_and_posts(engine, monkeypatch):
    owner = _owner(engine)
    card, posted = _play(engine, owner, "set_reminder_plan", {"steps": [3, 7, 14]}, monkeypatch)
    assert card["title"] == "Set the payment reminder plan"
    assert "business_date" not in card
    rows = _rows_by_label(card)
    assert [r["value"] for r in rows["Plan"]] == ["3, 7 and 14 days after the due date."]
    assert "First reminders tomorrow" in rows
    assert [b["text"] for b in card["books"]] == ["Nothing is posted."]
    assert posted["text"] == "Payment reminders: 3, 7 and 14 days after the due date."
    assert posted["data"] == {"steps": [3, 7, 14]}
    assert posted["ledger"] == []


def test_set_plan_default_when_left_out(engine, monkeypatch):
    owner = _owner(engine)
    card, posted = _play(engine, owner, "set_reminder_plan", {}, monkeypatch)
    assert card["filled_in"] == [
        {"field": "steps", "value": "3, 7, 14", "why": "default_plan",
         "text": "3, 7, 14: you did not send steps, so the default plan is used."}]
    assert posted["text"] == "Payment reminders: 3, 7 and 14 days after the due date."
    assert posted["data"] == {"steps": [3, 7, 14]}


def test_set_plan_sorts_and_dedupes(engine, monkeypatch):
    owner = _owner(engine)
    _, posted = _play(engine, owner, "set_reminder_plan", {"steps": [14, 3, 7, 3]}, monkeypatch)
    assert posted["data"] == {"steps": [3, 7, 14]}


def test_set_plan_off(engine, monkeypatch):
    owner = _owner(engine)
    _play(engine, owner, "set_reminder_plan", {"steps": [3, 7, 14]}, monkeypatch)
    card, posted = _play(engine, owner, "set_reminder_plan", {"steps": []}, monkeypatch)
    rows = _rows_by_label(card)
    assert [r["value"] for r in rows["Plan"]] == ["Off: no payment reminders are sent."]
    assert posted["text"] == "Payment reminders are off."
    assert posted["data"] == {"steps": []}
    out = _read(engine, owner, "list_due_reminders", {}, monkeypatch)
    assert out["text"] == "Payment reminders are off."
    assert out["data"]["count"] == 0


def test_set_plan_before_and_on_steps(engine, monkeypatch):
    owner = _owner(engine)
    _, posted = _play(engine, owner, "set_reminder_plan", {"steps": [-3, 7]}, monkeypatch)
    assert posted["text"] == "Payment reminders: 3 days before and 7 days after the due date."
    _, posted = _play(engine, owner, "set_reminder_plan", {"steps": [0]}, monkeypatch)
    assert posted["text"] == "Payment reminders: on the due date."
    _, posted = _play(engine, owner, "set_reminder_plan", {"steps": [1]}, monkeypatch)
    assert posted["text"] == "Payment reminders: 1 day after the due date."


def test_set_plan_invalid_steps_refused(engine, monkeypatch):
    owner = _owner(engine)
    out = _refuse(engine, owner, "set_reminder_plan", {"steps": [91]}, monkeypatch)
    assert out["code"] == "invalid_field"
    out = _refuse(engine, owner, "set_reminder_plan", {"steps": [-15]}, monkeypatch)
    assert out["code"] == "invalid_field"
    out = _refuse(engine, owner, "set_reminder_plan", {"steps": list(range(11))}, monkeypatch)
    assert out["code"] == "invalid_field"


def test_set_plan_replaces_the_old_plan(engine, monkeypatch):
    owner = _owner(engine)
    _play(engine, owner, "set_reminder_plan", {"steps": [3]}, monkeypatch)
    _, posted = _play(engine, owner, "set_reminder_plan", {"steps": [7]}, monkeypatch)
    assert posted["data"] == {"steps": [7]}
    from sqlalchemy import select

    from erpclaw_sales import reminders as rem

    with engine.connect() as conn:
        assert sorted(conn.execute(select(rem.reminder_plan.c.step_days)).scalars()) == [7]


# --- stop / resume -----------------------------------------------------------
def test_stop_and_resume_customer(engine, monkeypatch):
    owner = _owner(engine)
    card, posted = _play(engine, owner, "stop_reminders", {"customer": "Hooli"}, monkeypatch)
    assert card["title"] == "Stop payment reminders"
    assert posted["text"] == "Stopped reminders for Hooli."
    assert posted["data"] == {"customer": "Hooli"}
    out = _refuse(engine, owner, "stop_reminders", {"customer": "Hooli"}, monkeypatch)
    assert out["code"] == "reminder_stopped"
    _, posted = _play(engine, owner, "resume_reminders", {"customer": "Hooli"}, monkeypatch)
    assert posted["text"] == "Resumed reminders for Hooli."
    out = _refuse(engine, owner, "resume_reminders", {"customer": "Hooli"}, monkeypatch)
    assert out["code"] == "reminder_stopped"


def test_stop_and_resume_invoice(engine, monkeypatch):
    owner = _owner(engine)
    _, made = _play(engine, owner, "create_invoice",
                    {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]},
                    monkeypatch, "2026-11-01")
    number = made["data"]["number"]
    _, posted = _play(engine, owner, "stop_reminders", {"invoice": number}, monkeypatch)
    assert posted["text"] == f"Stopped reminders for invoice {number}."
    assert posted["data"] == {"invoice": number}
    out = _refuse(engine, owner, "stop_reminders", {"invoice": number}, monkeypatch)
    assert out["code"] == "reminder_stopped"
    _, posted = _play(engine, owner, "resume_reminders", {"invoice": number}, monkeypatch)
    assert posted["text"] == f"Resumed reminders for invoice {number}."


def test_stop_unknown_and_missing_target(engine, monkeypatch):
    owner = _owner(engine)
    out = _refuse(engine, owner, "stop_reminders", {"invoice": "INV-2026-00999"}, monkeypatch)
    assert out["code"] == "invoice_unknown"
    out = _refuse(engine, owner, "stop_reminders", {"customer": "Nobody Here"}, monkeypatch)
    assert out["code"] == "customer_unknown"
    out = _refuse(engine, owner, "stop_reminders", {}, monkeypatch)
    assert out["code"] == "invalid_field"
    out = _refuse(engine, owner, "stop_reminders",
                  {"customer": "Hooli", "invoice": "INV-2026-00001"}, monkeypatch)
    assert out["code"] == "invalid_field"

"""Scenarios for the reminder actions: one approved card each, on made-up books.

Moves money means posts to the ledger: sending a reminder stores its send row
and posts nothing, like the plan and the stops.
"""
from __future__ import annotations


def _run(engine, name: str, args: dict):
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def _open_invoice_number(engine) -> str:
    from sqlalchemy import select

    from erpclaw_sales import tables as t

    with engine.connect() as conn:
        return conn.execute(select(t.invoice.c.number).where(
            t.invoice.c.status.in_(("submitted", "partly_paid"))).order_by(
            t.invoice.c.number).limit(1)).scalar_one()


def set_reminder_plan(request, engine):
    return ({"steps": [3, 7, 14]},
            "Remind customers 3, 7 and 14 days after the due date.")


def stop_reminders(request, engine):
    return ({"customer": "Hooli"}, "No reminders for Hooli.")


def resume_reminders(request, engine):
    _run(engine, "stop_reminders", {"customer": "Hooli"})
    return ({"customer": "Hooli"}, "Remind Hooli again.")


def send_due_reminders(request, engine):
    _run(engine, "set_reminder_plan", {"steps": [3, 7, 14]})
    return ({}, "Send the due payment reminders.")


def send_payment_reminder(request, engine):
    number = _open_invoice_number(engine)
    return ({"invoice": number}, f"Remind them about {number} now.")


NO_MONEY_SCENARIOS = {
    "set_reminder_plan": set_reminder_plan,
    "stop_reminders": stop_reminders,
    "resume_reminders": resume_reminders,
    "send_due_reminders": send_due_reminders,
    "send_payment_reminder": send_payment_reminder,
}

NO_MONEY_UPDATES = {
    "send_due_reminders": {"sales_reminder": None},
    "send_payment_reminder": {"sales_reminder": None},
}

"""Scenarios for the recurring actions: one approved card each, on made-up books.

Moves money means posts to the ledger: only make_due_invoices posts.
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


def _schedule(engine, **over):
    args = {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "2"}],
            "unit": "month", "start_date": "2026-12-01"}
    args.update(over)
    return _run(engine, "create_recurring_invoice", args).data["number"]


def create_recurring_invoice(request, engine):
    return ({"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "2"}],
             "unit": "month", "start_date": "2026-12-01"},
            "Bill Hooli for 2 Copper Wire on the 1st of each month from 1 December.")


def change_recurring_invoice(request, engine):
    number = _schedule(engine)
    return ({"recurring": number, "discount_percent": 10},
            f"Give {number} a 10 percent discount.")


def pause_recurring_invoice(request, engine):
    number = _schedule(engine)
    return ({"recurring": number}, f"Pause {number}.")


def resume_recurring_invoice(request, engine):
    number = _schedule(engine)
    _run(engine, "pause_recurring_invoice", {"recurring": number})
    return ({"recurring": number}, f"Resume {number}.")


def end_recurring_invoice(request, engine):
    number = _schedule(engine)
    return ({"recurring": number}, f"End {number}.")


def skip_recurring_run(request, engine):
    number = _schedule(engine)
    return ({"recurring": number, "run_date": "2026-12-01"},
            f"Skip the 1 December run of {number}.")


def make_due_invoices(request, engine):
    _schedule(engine, start_date="2026-10-01")
    return ({}, "Make the due recurring invoices.")


NO_MONEY_SCENARIOS = {
    "create_recurring_invoice": create_recurring_invoice,
    "change_recurring_invoice": change_recurring_invoice,
    "pause_recurring_invoice": pause_recurring_invoice,
    "resume_recurring_invoice": resume_recurring_invoice,
    "end_recurring_invoice": end_recurring_invoice,
    "skip_recurring_run": skip_recurring_run,
}

MONEY_SCENARIOS = {"make_due_invoices": make_due_invoices}

# Non-money columns the state-only writes change on the schedule row (like
# change_item's name): pausing, resuming and ending move no amount.
NO_MONEY_UPDATES = {
    "create_recurring_invoice": {"sales_recurring": None, "sales_recurring_line": None},
    "change_recurring_invoice": {"sales_recurring": None, "sales_recurring_line": None},
    "pause_recurring_invoice": {"sales_recurring": ("state", "update_operation_key")},
    "resume_recurring_invoice": {"sales_recurring": ("state", "update_operation_key")},
    "end_recurring_invoice": {"sales_recurring": ("state", "update_operation_key")},
}

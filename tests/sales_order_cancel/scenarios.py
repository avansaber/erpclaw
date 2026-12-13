"""Scenario for cancelling a sales order: an order taken first, then cancelled; nothing posts."""
from __future__ import annotations


def cancel_sales_order(request, engine):
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    fields = {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "5"}],
              "delivery_date": "2026-11-30"}
    card = approvals.propose(engine, REGISTRY.contracts["create_sales_order"], fields)
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    number = out.data["number"]
    return ({"order": number}, f"Cancel sales order {number}.")


NO_MONEY_SCENARIOS = {"cancel_sales_order": cancel_sales_order}

NO_MONEY_UPDATES = {"cancel_sales_order": {"sales_order": None}}

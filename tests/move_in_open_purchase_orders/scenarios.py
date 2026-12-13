"""Scenario for an open purchase order brought from the old system: one order with nothing received or billed,
through its card. It writes the order's rows and posts nothing."""
from __future__ import annotations


def _run(engine, name: str, args: dict):
    """One approved card through the real path; the scenario fails otherwise."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def import_movein_open_purchase_order(request, engine):
    _run(engine, "add_supplier", {"name": "Elm Bearing Foundry"})
    return ({"supplier": "Elm Bearing Foundry",
             "items": [{"item": "Copper Wire", "quantity": "2", "rate": "28.00", "account": "Electricity"}],
             "delivery_date": "2026-11-20", "import_ref": "OLD-PO-7"},
            "Bring in open purchase order OLD-PO-7: we ordered 2 Copper Wire at 28.00 from Elm Bearing Foundry "
            "for delivery on 20 Nov 2026; nothing has arrived or been billed.")


NO_MONEY_SCENARIOS = {"import_movein_open_purchase_order": import_movein_open_purchase_order}

NO_MONEY_UPDATES = {"import_movein_open_purchase_order": {"purchase_order": None, "purchase_order_line": None}}

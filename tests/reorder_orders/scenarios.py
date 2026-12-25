"""Scenario for the order from proposals: one item under its level with a preferred supplier, and the card
that orders it. The order writes its rows and posts nothing."""


def _run(engine, name: str, args: dict):
    """One approved card through the real path; the tests fail otherwise."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def order_from_proposals(request, engine):
    _run(engine, "add_warehouse", {"name": "Main Warehouse", "default": True})
    _run(engine, "add_item", {"name": "Proposal Widget", "price": "20.00", "kind": "stock",
                              "valuation_method": "moving_average"})
    _run(engine, "add_supplier", {"name": "Harbor Paper Supply"})
    _run(engine, "set_reorder_level", {"item": "Proposal Widget", "warehouse": "Main Warehouse", "level": "20",
                                       "quantity": "50", "supplier": "Harbor Paper Supply"})
    return ({"delivery_date": "2026-11-20"}, "Order what needs reordering, for delivery on " + "20 Nov" + ".")


NO_MONEY_SCENARIOS = {"order_from_proposals": order_from_proposals}

NO_MONEY_UPDATES = {"order_from_proposals": {"purchase_order": None, "purchase_order_line": None}}

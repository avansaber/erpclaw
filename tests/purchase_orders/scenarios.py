"""Scenarios for the purchase orders of the purchases plugin: the order card writes the
order rows and posts nothing."""


def _run(engine, name: str, args: dict):
    """One approved card through the real path; the tests fail otherwise."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def create_purchase_order(request, engine):
    _run(engine, "add_supplier", {"name": "Harbor Paper Supply"})
    return ({"supplier": "Harbor Paper Supply", "delivery_date": "2026-11-20",
             "lines": [{"item": "Copper Wire", "quantity": "2", "rate": "28.00",
                        "account": "Electricity"}]},
            "Order 2 Copper Wire from Harbor Paper Supply for 20 Nov.")


MONEY_SCENARIOS = {"create_purchase_order": create_purchase_order}

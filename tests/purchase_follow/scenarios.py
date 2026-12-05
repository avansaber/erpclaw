"""No-money scenario for the order confirmation: a submitted order takes the
supplier's number, and the books stay as they were but for the order's own
follow columns.
"""


def _run(engine, name: str, args: dict):
    """One approved card through the real path; the tests fail otherwise."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def record_order_confirmation(request, engine):
    _run(engine, "add_supplier", {"name": "Inkwell Office Supply"})
    made = _run(engine, "create_purchase_order",
                {"supplier": "Inkwell Office Supply", "delivery_date": "2026-11-20",
                 "lines": [{"item": "Copper Wire", "quantity": "2", "rate": "28.00",
                            "account": "Electricity"}]})
    number = made.data["number"]
    return ({"order": number, "confirmation": "SUP-991"},
            f"Record the supplier confirmation SUP-991 on {number}.")


NO_MONEY_SCENARIOS = {"record_order_confirmation": record_order_confirmation}

NO_MONEY_UPDATES = {"record_order_confirmation": {"purchase_order": ("status", "confirmed_at",
                                                                     "confirmation_no")}}

"""Scenario for change_sales_order: an order taken, then changed before any delivery."""


def _run(engine, name: str, args: dict):
    """One approved card through the real path; the tests fail otherwise."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def change_sales_order(request, engine):
    out = _run(engine, "create_sales_order",
               {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "5"}],
                "delivery_date": "2026-11-30"})
    number = out.data["number"]
    return ({"order": number,
             "items": [{"item": "Copper Wire", "quantity": "5"}, {"item": "Circuit Board", "quantity": "1"}],
             "delivery_date": "2026-12-04"},
            f"Add 1 Circuit Board to sales order {number} and move its delivery to 4 December 2026.")


NO_MONEY_SCENARIOS = {"change_sales_order": change_sales_order}

NO_MONEY_UPDATES = {"change_sales_order": {"sales_order": None, "sales_order_line": None,
                                           "sales_order_revision": None}}

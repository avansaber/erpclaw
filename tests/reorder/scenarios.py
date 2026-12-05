"""No-money scenario for the reorder level: a level is set and nothing posts."""


def _run(engine, name: str, args: dict):
    """One approved card through the real path; the tests fail otherwise."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def set_reorder_level(request, engine):
    _run(engine, "add_warehouse", {"name": "Main Warehouse", "default": True})
    _run(engine, "add_item", {"name": "Reorder Widget", "price": "20.00", "kind": "stock",
                              "valuation_method": "moving_average"})
    return ({"item": "Reorder Widget", "warehouse": "Main Warehouse", "level": "20", "quantity": "50"},
            "Reorder Reorder Widget in Main Warehouse when 20 or fewer are left, 50 at a time.")


NO_MONEY_SCENARIOS = {"set_reorder_level": set_reorder_level}

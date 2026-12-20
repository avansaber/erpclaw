"""The no-money scenario of the default bin: an item's default bin in a warehouse is set; nothing posts."""


def _run(engine, name: str, args: dict):
    """One approved card through the real path; the tests fail otherwise."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def set_default_bin(request, engine):
    _run(engine, "add_warehouse", {"name": "Main Warehouse", "default": True})
    _run(engine, "add_item", {"name": "Bin Widget", "price": "20.00", "kind": "stock",
                              "valuation_method": "moving_average"})
    _run(engine, "add_bin", {"warehouse": "Main Warehouse", "code": "A-01"})
    return ({"item": "Bin Widget", "warehouse": "Main Warehouse", "bin": "A-01"},
            "Put Bin Widget received into Main Warehouse with no bin into bin A-01.")


NO_MONEY_SCENARIOS = {"set_default_bin": set_default_bin}

"""Unit writes approved over real books with an existing ledger."""


def add_unit(request, engine):
    return ({"name": "Box", "category": "Count", "factor": "1"},
            "Add Box as the base unit of a new Count category.")


def set_item_units(request, engine):
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts["add_unit"],
                             {"name": "Box", "category": "unit", "factor": "12"})
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out
    return ({"item": "Copper Wire", "purchase_unit": "Box"}, "Copper Wire now buys with purchase unit Box.")


NO_MONEY_UPDATES = {"set_item_units": {"item": ("unit", "purchase_unit", "sales_unit")}}

NO_MONEY_SCENARIOS = {"add_unit": add_unit, "set_item_units": set_item_units}

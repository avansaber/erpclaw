"""No-money scenarios for the warehouse tools."""
from erpclaw_core.common import new_id


def add_warehouse(request, engine):
    name = f"Harbor Annex {new_id()[:8]}"
    return ({"name": name}, f"Add a warehouse called {name}.")


def change_warehouse(request, engine):
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    name = f"Harbor Annex {new_id()[:8]}"
    card = approvals.propose(engine, REGISTRY.contracts["add_warehouse"], {"name": name})
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out
    return ({"warehouse": name, "name": f"{name} Storefront"},
            f"Rename {name} to {name} Storefront.")


NO_MONEY_SCENARIOS = {"add_warehouse": add_warehouse, "change_warehouse": change_warehouse}

NO_MONEY_UPDATES = {"change_warehouse": {"stock_warehouse": ("name", "is_default")}}

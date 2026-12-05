"""No-money scenarios for the bin writes: a bin is added, a bin is renamed, and goods move into a bin; nothing
posts and the warehouse total stays the same."""


def _run(engine, name: str, args: dict):
    """One approved card through the real path; the tests fail otherwise."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def _store(engine) -> None:
    _run(engine, "add_warehouse", {"name": "Main Warehouse", "default": True})


def add_bin(request, engine):
    _store(engine)
    return {"warehouse": "Main Warehouse", "code": "A-01"}, "Add bin A-01 to Main Warehouse."


def rename_bin(request, engine):
    _store(engine)
    _run(engine, "add_bin", {"warehouse": "Main Warehouse", "code": "A-01"})
    return ({"warehouse": "Main Warehouse", "bin": "A-01", "code": "B-01"},
            "Rename bin A-01 in Main Warehouse to B-01.")


def move_between_bins(request, engine):
    _store(engine)
    _run(engine, "add_item", {"name": "Bin Widget", "price": "20.00", "kind": "stock",
                              "valuation_method": "moving_average"})
    _run(engine, "record_opening_stock", {"lines": [
        {"item": "Bin Widget", "warehouse": "Main Warehouse", "quantity": "100", "rate": "12.00"}]})
    _run(engine, "add_bin", {"warehouse": "Main Warehouse", "code": "A-01"})
    return ({"warehouse": "Main Warehouse", "item": "Bin Widget", "quantity": "60", "to_bin": "A-01"},
            "Put 60 Bin Widget into bin A-01.")


NO_MONEY_SCENARIOS = {"add_bin": add_bin, "rename_bin": rename_bin, "move_between_bins": move_between_bins}

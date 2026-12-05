"""No-money scenarios for the pick list writes: a pick list is made for a sales order, and one is cancelled; neither
moves stock or posts."""


def _run(engine, name: str, args: dict):
    """One approved card through the real path; the tests fail otherwise."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def _order(engine) -> str:
    """Main Warehouse holding 100 Pick Widget, and a sales order of 10 for Hooli; the order's number."""
    _run(engine, "add_warehouse", {"name": "Main Warehouse", "default": True})
    _run(engine, "add_item", {"name": "Pick Widget", "price": "20.00", "kind": "stock",
                              "valuation_method": "moving_average"})
    _run(engine, "record_opening_stock", {"lines": [
        {"item": "Pick Widget", "warehouse": "Main Warehouse", "quantity": "100", "rate": "12.00"}]})
    out = _run(engine, "create_sales_order", {"customer": "Hooli", "items": [{"item": "Pick Widget", "quantity": "10"}],
                                              "delivery_date": "2026-11-30"})
    return out.data["number"]


def make_pick_list(request, engine):
    number = _order(engine)
    return {"order": number}, f"Make a pick list for sales order {number}."


def cancel_pick_list(request, engine):
    out = _run(engine, "make_pick_list", {"order": _order(engine)})
    number = out.data["number"]
    return {"pick": number}, f"Cancel pick list {number}."


NO_MONEY_SCENARIOS = {"make_pick_list": make_pick_list, "cancel_pick_list": cancel_pick_list}

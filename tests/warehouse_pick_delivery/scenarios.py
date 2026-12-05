"""No-money scenario for confirming a pick: a pick list made for a sales order is confirmed as picked in full; it
moves no stock and posts nothing (the delivery that carries it posts)."""


def _run(engine, name: str, args: dict):
    """One approved card through the real path; the tests fail otherwise."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def confirm_pick(request, engine):
    """Main Warehouse holding 100 Confirm Widget, a sales order of 10 for Hooli, and its pick list."""
    _run(engine, "add_warehouse", {"name": "Main Warehouse", "default": True})
    _run(engine, "add_item", {"name": "Confirm Widget", "price": "20.00", "kind": "stock",
                              "valuation_method": "moving_average"})
    _run(engine, "record_opening_stock", {"lines": [
        {"item": "Confirm Widget", "warehouse": "Main Warehouse", "quantity": "100", "rate": "12.00"}]})
    order = _run(engine, "create_sales_order", {"customer": "Hooli", "delivery_date": "2026-11-30",
                                                "items": [{"item": "Confirm Widget", "quantity": "10"}]})
    number = _run(engine, "make_pick_list", {"order": order.data["number"]}).data["number"]
    return {"pick": number}, f"The picker picked all of pick list {number}."


NO_MONEY_SCENARIOS = {"confirm_pick": confirm_pick}

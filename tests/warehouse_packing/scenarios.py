"""No-money scenario for packing a pick: a confirmed pick list's goods go into a closed box; it moves no stock and
posts nothing (the delivery that carries the pick posts)."""


def _run(engine, name: str, args: dict):
    """One approved card through the real path; the tests fail otherwise."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def pack_pick(request, engine):
    """Main Warehouse holding 100 Pack Widget, a sales order of 10 for Hooli, and its pick list confirmed."""
    _run(engine, "add_warehouse", {"name": "Main Warehouse", "default": True})
    _run(engine, "add_item", {"name": "Pack Widget", "price": "20.00", "kind": "stock",
                              "valuation_method": "moving_average"})
    _run(engine, "record_opening_stock", {"lines": [
        {"item": "Pack Widget", "warehouse": "Main Warehouse", "quantity": "100", "rate": "12.00"}]})
    order = _run(engine, "create_sales_order", {"customer": "Hooli", "delivery_date": "2026-11-30",
                                                "items": [{"item": "Pack Widget", "quantity": "10"}]})
    number = _run(engine, "make_pick_list", {"order": order.data["number"]}).data["number"]
    _run(engine, "confirm_pick", {"pick": number})
    return ({"pick": number, "lines": [{"item": "Pack Widget", "quantity": "10"}], "close": True},
            f"Pack the 10 widgets of pick list {number} into a box and close it.")


NO_MONEY_SCENARIOS = {"pack_pick": pack_pick}

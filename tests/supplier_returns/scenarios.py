"""The supplier return's scenario: part of a receipt goes back, debiting what is not yet billed."""


def _run(engine, name: str, args: dict):
    """One approved card through the real path; the tests fail otherwise."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def return_to_supplier(request, engine):
    _run(engine, "add_supplier", {"name": "Northfield Parts"})
    _run(engine, "add_item", {"name": "Return Bracket", "unit": "each", "price": "30.00",
                              "kind": "stock", "valuation_method": "fifo"})
    order = _run(engine, "create_purchase_order", {
        "supplier": "Northfield Parts", "delivery_date": "2026-11-20",
        "lines": [{"item": "Return Bracket", "quantity": "10", "rate": "30.00"}]})
    _run(engine, "receive_purchase_order", {
        "order": order.data["number"],
        "lines": [{"item": "Return Bracket", "received": "10"}]})
    return ({"receipt": "PRN-2026-00001",
             "lines": [{"item": "Return Bracket", "quantity": "2", "reason": "failed testing"}]},
            "Send 2 Return Bracket back to Northfield Parts.")


MONEY_SCENARIOS = {"return_to_supplier": return_to_supplier}

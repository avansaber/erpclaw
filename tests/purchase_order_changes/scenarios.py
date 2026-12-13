"""Scenarios for the purchase order change, cancel and close cards: the change stores new order rows and
posts nothing; the cancel and the close leave every money figure but the order's own state columns unchanged."""

from datetime import date, timedelta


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
    _run(engine, "add_supplier", {"name": "Lakeside Paper Supply"})
    _run(engine, "add_item", {"name": "Bookkeeping", "price": "30.00"})
    out = _run(engine, "create_purchase_order", {
        "supplier": "Lakeside Paper Supply",
        "delivery_date": (date.today() + timedelta(days=30)).isoformat(),
        "lines": [{"item": "Bookkeeping", "quantity": "6", "rate": "30.00", "account": "6200"}]})
    return out.data["number"]


def change_purchase_order(request, engine):
    number = _order(engine)
    return ({"order": number, "lines": [{"line": 1, "quantity": "8"}]},
            f"Change {number}: line 1 to 8.")


def cancel_purchase_order(request, engine):
    number = _order(engine)
    return ({"order": number}, f"Cancel {number}.")


def close_purchase_orders(request, engine):
    first = _order(engine)
    second_out = _run(engine, "create_purchase_order", {
        "supplier": "Lakeside Paper Supply",
        "delivery_date": (date.today() + timedelta(days=30)).isoformat(),
        "lines": [{"item": "Bookkeeping", "quantity": "2", "rate": "30.00", "account": "6200"}]})
    return ({"orders": [first, second_out.data["number"]]}, "Close both orders.")


NO_MONEY_SCENARIOS = {"change_purchase_order": change_purchase_order,
                      "cancel_purchase_order": cancel_purchase_order,
                      "close_purchase_orders": close_purchase_orders}

NO_MONEY_UPDATES = {"change_purchase_order": {"purchase_order": None, "purchase_order_line": None},
                    "cancel_purchase_order": {"purchase_order": ("status", "cancelled_at")},
                    "close_purchase_orders": {"purchase_order": ("status", "closed_at")}}

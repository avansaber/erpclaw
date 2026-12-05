"""No-money scenario for the purchase order mail: mailing an order queues
one message and, on the first send, stamps the order. It posts nothing.
"""
from __future__ import annotations


def _run(engine, name: str, args: dict):
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def _stock(engine) -> None:
    """Copper Wire as a stocked good, as the goods seeds keep it."""
    from erpclaw_core.common import company_ctx
    from erpclaw_core.masters import find_item, mark_stock_item

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        item = find_item(ctx, "Copper Wire")
        if item["kind"] != "stock":
            mark_stock_item(ctx, item["id"])


def email_purchase_order(request, engine):
    _stock(engine)
    _run(engine, "add_supplier", {"name": "City Power", "email": "billing@citypower.example"})
    number = _run(engine, "create_purchase_order", {
        "supplier": "City Power", "delivery_date": "2026-11-20",
        "lines": [{"item": "Copper Wire", "quantity": "4"}]}).data["number"]
    return ({"order": number}, f"Mail {number} to City Power.")


NO_MONEY_SCENARIOS = {"email_purchase_order": email_purchase_order}

# The first send stamps the order and moves its status; no amount changes.
NO_MONEY_UPDATES = {"email_purchase_order": {"purchase_order": ("status", "sent_at")}}

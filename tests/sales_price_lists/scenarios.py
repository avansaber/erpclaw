"""Scenarios for the price list writes: one rate set on a list, and a customer linked to that list."""


def _run(engine, name: str, args: dict):
    """One approved card through the real path; the tests fail otherwise."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def set_item_price(request, engine):
    return ({"price_list": "Wholesale", "item": "Copper Wire", "rate": "25.00"},
            "Set the Wholesale rate of Copper Wire to 25.00.")


def set_customer_price_list(request, engine):
    _run(engine, "set_item_price",
         {"price_list": "Wholesale", "item": "Copper Wire", "rate": "25.00"})
    return ({"customer": "Hooli", "price_list": "Wholesale"},
            "Link Hooli to the Wholesale price list.")


NO_MONEY_SCENARIOS = {"set_item_price": set_item_price,
                        "set_customer_price_list": set_customer_price_list}

NO_MONEY_UPDATES = {"set_item_price": {"sales_price_list": None, "sales_item_price": None}}

"""The no-money scenario of putting an item in a category."""


def set_item_category(request, engine):
    return ({"item": "Copper Wire", "category": "Wire / Copper"},
            "Put Copper Wire in Wire / Copper.")


NO_MONEY_SCENARIOS = {"set_item_category": set_item_category}

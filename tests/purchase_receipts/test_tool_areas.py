"""The receipt tools sit in the purchase orders area, read from declarations."""
from __future__ import annotations


def _area(place) -> str | None:
    if place is None:
        return None
    for key in ("area", "name"):
        value = getattr(place, key, None)
        if isinstance(value, str):
            return value
    if isinstance(place, dict):
        for key in ("area", "name"):
            if isinstance(place.get(key), str):
                return place[key]
    if isinstance(place, (list, tuple)) and place and isinstance(place[0], str):
        return place[0]
    return None


def test_receipt_tools_are_placed_in_purchase_orders():
    from erpclaw_core.plugins import REGISTRY, load_plugins
    from erpclaw_purchases import receipt_cancel, receipts

    load_plugins()
    manifest = REGISTRY.plugins["purchases"].manifest
    found = dict(getattr(manifest, "tool_areas", {}))
    seen = 0
    for module in (receipts, receipt_cancel):
        for name, place in module.DECLARES["tool_areas"].items():
            assert _area(place) == "purchase_orders", (name, place)
            assert _area(found.get(name)) == "purchase_orders", (name, found.get(name))
            assert name in REGISTRY.contracts
            seen += 1
    assert seen == 2

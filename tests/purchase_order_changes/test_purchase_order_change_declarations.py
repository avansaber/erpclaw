"""The change, cancel and close tools sit in their area, read from the declarations."""
from __future__ import annotations

from erpclaw_core.contracts import WriteContract
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_purchases.order_changes import CONTRACTS, DECLARES

AREA = "purchase_orders"


def test_tools_sit_in_their_area_with_their_rights_and_amounts():
    load_plugins()
    names = {c.name for c in CONTRACTS}
    assert names <= set(REGISTRY.contracts)
    for contract in CONTRACTS:
        assert isinstance(contract, WriteContract)
        assert DECLARES["tool_areas"][contract.name].area == AREA
    for name, right in DECLARES["rights"].items():
        assert name in names
        assert right == "reverse"
    # None of the three posts to the books; the change is listed for approval amounts, and declares its total.
    assert {c.name for c in CONTRACTS if REGISTRY.contracts[c.name].moves_money} == set()
    assert DECLARES["approval_amounts"] == ["change_purchase_order"]
    assert all(REGISTRY.contracts[name].amounts == ("total",) for name in DECLARES["approval_amounts"])
    places = [DECLARES["tool_areas"][contract.name].place for contract in CONTRACTS]
    assert places == sorted(places) and len(set(places)) == len(places)

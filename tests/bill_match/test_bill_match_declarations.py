"""The tolerance, cover and discrepancy tools sit in their areas, read from the declarations."""
from __future__ import annotations

from erpclaw_core.contracts import Contract, WriteContract, moves_money
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_purchases import cover, discrepancy, match_settings


def _modules():
    return (match_settings, cover, discrepancy)


def test_tools_sit_in_their_declared_areas_with_distinct_places():
    load_plugins()
    seen: dict[str, list] = {}
    for module in _modules():
        for contract in module.CONTRACTS:
            assert contract.name in REGISTRY.contracts
            assert REGISTRY.contracts[contract.name] is contract
            placed = module.DECLARES["tool_areas"][contract.name]
            manifest = REGISTRY.plugins["purchases"].manifest
            assert manifest.tool_areas[contract.name] == placed
            seen.setdefault(placed.area, []).append(placed.place)
    assert set(seen) == {"purchases", "purchase_orders"}
    for places in seen.values():
        assert places == sorted(places) and len(set(places)) == len(places)


def test_writes_move_no_money_and_the_read_declares_its_amounts():
    load_plugins()
    for module in (match_settings, cover):
        for contract in module.CONTRACTS:
            assert isinstance(contract, WriteContract)
            assert moves_money(contract) is False
            assert contract.amounts == ()
    for contract in discrepancy.CONTRACTS:
        assert type(contract) is Contract
        assert contract.effect == "read"
        assert contract.amounts == ("unbilled_value",)
        assert set(contract.amounts) == set(discrepancy.AMOUNTS)

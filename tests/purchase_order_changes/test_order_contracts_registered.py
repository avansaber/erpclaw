"""The purchases plugin registers the order create, change, cancel and close contracts itself, by its module list."""
from __future__ import annotations

from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_purchases import order_changes, orders


def test_order_contracts_join_the_purchases_plugin_by_their_modules():
    load_plugins()
    contracts = [orders.CREATE_PURCHASE_ORDER, *order_changes.CONTRACTS]
    assert len(contracts) == 4
    for contract in contracts:
        assert contract.name in REGISTRY.contracts, contract.name
        assert REGISTRY.contracts[contract.name] is contract, contract.name
        assert REGISTRY.contract_plugin[contract.name] == "purchases", contract.name

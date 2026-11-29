"""Every write action in the registry has a scenario, so every check that walks the scenarios covers all of them.

A scenario lives in its plugin's tests folder (`tests/<folder>/scenarios.py`): in `MONEY_SCENARIOS` when the
action posts to the ledger, in `NO_MONEY_SCENARIOS` when it does not. No action is an exception. Made-up books only.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

from erpclaw_core.plugins import REGISTRY, load_plugins

TESTS = Path(__file__).resolve().parent


def _scenario_data(attribute) -> dict:
    found = {}
    for path in sorted(TESTS.glob("*/scenarios.py")):
        spec = importlib.util.spec_from_file_location(f"scenarios_{path.parent.name}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        found.update(getattr(module, attribute, {}))
    return found


def test_every_write_action_has_a_scenario():
    load_plugins()  # every plugin counts, whether these books switch it on or not
    scenarios = {**_scenario_data("NO_MONEY_SCENARIOS"), **_scenario_data("MONEY_SCENARIOS")}
    writes = sorted(name for name, contract in REGISTRY.contracts.items() if contract.effect != "read")
    assert writes, "the registry holds no write action"
    missing = [name for name in writes if name not in scenarios]
    assert not missing, f"write actions without a scenario: {missing}"
    dangling = sorted(name for name in scenarios if name not in REGISTRY.contracts)
    assert not dangling, f"scenarios without a write action in the registry: {dangling}"

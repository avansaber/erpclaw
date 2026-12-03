"""Shared pieces of the kit's own tests: the scenarios of the suite's folders, and one-scenario targets."""
from __future__ import annotations

import importlib.util
from pathlib import Path

from erpclaw_core.plugins import REGISTRY
from erpclaw_plugin_kit.target import Target

TESTS = Path(__file__).resolve().parent.parent


def scenario_data(attribute: str) -> dict:
    """One scenarios dict (`MONEY_SCENARIOS`, `NO_MONEY_SCENARIOS`) merged over the suite's folders."""
    found = {}
    for path in sorted(TESTS.glob("*/scenarios.py")):
        spec = importlib.util.spec_from_file_location(f"kit_scenarios_{path.parent.name}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        found.update(getattr(module, attribute, {}))
    return found


def all_scenarios() -> dict:
    """Every action's scenario, by action name."""
    return {**scenario_data("NO_MONEY_SCENARIOS"), **scenario_data("MONEY_SCENARIOS")}


def one(action: str, request) -> Target:
    """A target of the action's own plugin with that action's scenario alone."""
    scenarios = all_scenarios()
    return Target(plugin=REGISTRY.plugins[REGISTRY.contract_plugin[action]],
                  scenarios={action: lambda engine: scenarios[action](request, engine)}, upgrades=[],
                  loaded_alone=False)

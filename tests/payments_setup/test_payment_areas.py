"""The payments tools sit in the payments area, read from the declarations."""
from __future__ import annotations

from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_payments import keys as keys_module
from erpclaw_payments import payment_setup


def test_tools_sit_in_payments_area():
    load_plugins()
    manifest = REGISTRY.plugins["payments"].manifest
    contracts = [c.name for c in (*payment_setup.CONTRACTS, *keys_module.CONTRACTS)]
    assert contracts, "the set-up and key modules declare no contract"
    for name in contracts:
        assert name in REGISTRY.contracts
        assert manifest.tool_areas[name].area == "payments"
    assert {manifest.tool_areas[name].place for name in contracts} == {10, 70}


def test_setup_action_and_area_declared():
    load_plugins()
    manifest = REGISTRY.plugins["payments"].manifest
    assert manifest.setup_action == "set_up_payments"
    assert "payments" in {area.key for area in manifest.areas}

"""`load_only`: one fill with exactly the given plugins, then the registry is set.

Owner: core. Level: 3 (the contract kit).
"""
from __future__ import annotations

import subprocess
import sys

SCRIPT = """
from importlib.metadata import entry_points

from erpclaw_core.plugins import REGISTRY, _load_entry_point, load_only, load_plugins

by_name = {ep.name: ep for ep in entry_points(group="erpclaw.plugins")}
chart = _load_entry_point(by_name["chart"])
found = load_only([chart])
assert found is REGISTRY
assert REGISTRY.order == ["core", "chart"], REGISTRY.order
assert set(REGISTRY.plugins) == {"core", "chart"}
assert load_plugins() is REGISTRY
try:
    load_only([chart])
except Exception as e:
    assert "already loaded" in str(e), e
else:
    raise AssertionError("a second fill was not refused")
print("load-only-ok")
"""


def test_load_only_fills_once_with_exactly_the_given_plugins():
    proc = subprocess.run([sys.executable, "-I", "-c", SCRIPT],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "load-only-ok"

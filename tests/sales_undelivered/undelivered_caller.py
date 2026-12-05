"""A planted caller for the undelivered-lines tests: another plugin that declares the sales read service
and calls it from its own side of the boundary. Nothing here ships: it is registered for one test and installed
only into the test books."""
from __future__ import annotations

from erpclaw_core.plugins import Plugin

CALLER = "undelivered_caller"


def caller_plugin() -> Plugin:
    """The planted plugin, declaring the one sales service."""
    from test_plugins import plug  # tests/ is on the path

    return plug(CALLER, contracts=[],
                declare={"depends": {"sales": ">=0.0.1"}, "uses": ["sales.undelivered_lines"]})

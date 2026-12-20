"""Check 3 on the engine's own branches: from nothing to the head, one revision at a time, touching
only the branch's own tables. (Owner: the core; level 3, the contract kit.)
"""
from __future__ import annotations

import pytest

from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_plugin_kit import check_migrations
from erpclaw_plugin_kit.target import Target

load_plugins()

BRANCHES = sorted(n for n in REGISTRY.order if n != "core" and REGISTRY.plugins[n].migrations)


def test_check_3_lists_every_plugin_with_a_branch():
    assert BRANCHES, "no plugin ships a branch"


@pytest.mark.parametrize("name", BRANCHES)
@pytest.mark.postgres_only('migration history')
def test_check_3_passes_for_a_branch(engine, name):
    target = Target(plugin=REGISTRY.plugins[name], scenarios={}, upgrades=[], loaded_alone=False)
    assert check_migrations.run(target, engine) == []

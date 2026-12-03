"""Check 8 on the engine's own plugins, and on a planted switch-off that drops a table.

After the target's scenarios played, switch it off: the books open, its tools are gone from the tool list for the
owner, no table is dropped and its rows are the same. Then switch it on through the switch-on card: the tools are
back and the rows the same. (Owner: the core; level 3, the contract kit.)
"""
from __future__ import annotations

import pytest

from erpclaw_core.plugins import MESSAGE_SLOTS, REGISTRY, disable_plugin, install_plugin, load_plugins
from erpclaw_plugin_kit import check_switch
from erpclaw_plugin_kit.target import Target
from tests.kit.kit_helpers import all_scenarios

load_plugins()


def _pairs() -> list[tuple[str, str | None]]:
    """Each plugin but core with each of its write actions, or alone when it has no write."""
    pairs = []
    for name in REGISTRY.order:
        if name == "core":
            continue
        writes = sorted(c.name for c in REGISTRY.plugins[name].contracts if c.effect != "read")
        pairs += [(name, action) for action in writes] if writes else [(name, None)]
    return pairs


PAIRS = _pairs()


def test_check_8_lists_every_plugin_but_core():
    assert sorted({name for name, _ in PAIRS}) == sorted(n for n in REGISTRY.order if n != "core")


def _recorded(engine, name: str) -> None:
    """Record the plugin when the books do not hold it, disabling the connector in its way first."""
    if name in check_switch.install_rows(engine):
        return
    if MESSAGE_SLOTS & set(REGISTRY.plugins[name].slots):
        with engine.begin() as conn:
            for other, status in check_switch.install_rows(engine).items():
                if (status == "installed" and other in REGISTRY.plugins
                        and MESSAGE_SLOTS & set(REGISTRY.plugins[other].slots)):
                    disable_plugin(conn, other)
    install_plugin(engine, name)


@pytest.mark.parametrize("name,action", PAIRS)
def test_check_8_passes_for_a_plugin(request, engine, name, action):
    scenarios = all_scenarios()
    frozen = {}
    if action:  # the scenario owns its preconditions (one disables a connector and installs its plugin), so it runs
        # before the recording below: recording then only fills the gap when the plugin is still unrecorded.
        args, words = scenarios[action](request, engine)
        frozen = {action: lambda engine, _args=args, _words=words: (_args, _words)}
    _recorded(engine, name)
    target = Target(plugin=REGISTRY.plugins[name], scenarios=frozen, upgrades=[], loaded_alone=False)
    assert check_switch.run(target, engine) == []


def test_check_8_switches_on_a_plugin_that_is_off_first(engine):
    rows = check_switch.install_rows(engine)
    name = next(n for n in REGISTRY.order
                if n != "core" and not check_switch.dependents(n, rows))
    with engine.begin() as conn:
        disable_plugin(conn, name)
    assert check_switch.install_rows(engine)[name] != "installed"
    target = Target(plugin=REGISTRY.plugins[name], scenarios={}, upgrades=[], loaded_alone=False)
    assert check_switch.run(target, engine) == []
    assert check_switch.install_rows(engine)[name] == "installed"


def test_check_8_names_a_switch_off_that_drops_the_plugins_table(engine, monkeypatch):
    name = next(n for n in REGISTRY.order
                if n != "core" and REGISTRY.plugins[n].manifest.owned_tables)
    table = REGISTRY.plugins[name].manifest.owned_tables[0]
    real = check_switch.disable_plugin

    def dropping(conn, target: str) -> None:
        real(conn, target)
        if target == name:
            conn.exec_driver_sql(f'DROP TABLE "{table}"')

    monkeypatch.setattr(check_switch, "disable_plugin", dropping)
    target = Target(plugin=REGISTRY.plugins[name], scenarios={}, upgrades=[], loaded_alone=False)
    problems = check_switch.run(target, engine)
    assert any("dropped" in p for p in problems), problems

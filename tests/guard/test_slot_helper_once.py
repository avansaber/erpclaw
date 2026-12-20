"""Guard: one helper holds the switch-on refusals of a filled slot, and set-up never meets them.

The rule "at most one switched-on app fills each one-filler slot in a set of books" is checked at three switch-on
places: an install, a straight switch-on and the switch-on card. Each calls the one helper, so the three cannot drift
apart, and no copy of the mail pair's refusal is left beside it. New books switch on many apps at once; no two of
them fill one slot whose cardinality is one, so the helper never stops a set-up.
"""
from __future__ import annotations

import ast
from pathlib import Path

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.plugins import REGISTRY, SLOTS, load_plugins

CORE = Path(__file__).resolve().parents[2] / "packages" / "erpclaw-core" / "src" / "erpclaw_core"
FILES = ("plugins.py", "plugin_switch.py")
HELPER = "_check_filler_slots"


def _functions(tree: ast.Module) -> dict[str, ast.FunctionDef]:
    return {node.name: node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}


def _calls(fn: ast.FunctionDef, name: str) -> int:
    return sum(1 for node in ast.walk(fn) if isinstance(node, ast.Call)
               and isinstance(node.func, ast.Name) and node.func.id == name)


def _one_filler_slots() -> list[str]:
    return [slot for slot, cardinality in SLOTS.items() if cardinality == "one"]


def test_one_slot_helper():
    texts = {name: (CORE / name).read_text(encoding="utf-8") for name in FILES}
    assert sum(text.count("message_connector_installed") for text in texts.values()) == 1
    trees = {name: ast.parse(text) for name, text in texts.items()}
    defined = {name: [fn for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef) and fn.name == HELPER]
               for name, tree in trees.items()}
    assert (len(defined["plugins.py"]), len(defined["plugin_switch.py"])) == (1, 0)
    helper = defined["plugins.py"][0]
    assert "message_connector_installed" in ast.unparse(helper)
    callers = {(name, fn.name): _calls(fn, HELPER) for name, tree in trees.items()
               for fn in _functions(tree).values() if _calls(fn, HELPER)}
    assert callers == {("plugins.py", "_install_checks"): 1, ("plugins.py", "enable_plugin"): 1,
                       ("plugin_switch.py", "_check_can_enable"): 1}
    # the mail pair's set is read in these two files only inside the helper, where it is defined aside
    outside = [(name, node.lineno) for name, tree in trees.items() for node in ast.walk(tree)
               if isinstance(node, ast.Name) and node.id == "MESSAGE_SLOTS" and isinstance(node.ctx, ast.Load)
               and not any(node in ast.walk(fn) for fn in defined["plugins.py"] if name == "plugins.py")]
    assert outside == []


def test_set_up_switches_on_one_filler_per_slot(engine):
    """The default-tier apps, which new owner books switch on, fill each one-filler slot at most once; and the apps
    the test books' set-up switched on fill each one-filler slot at most once."""
    load_plugins()
    default = [name for name in REGISTRY.order if REGISTRY.plugins[name].manifest.tier == "default"]
    with engine.connect() as conn:
        switched_on = sorted(conn.execute(select(m.plugin_install.c.name).where(
            m.plugin_install.c.status == "installed")).scalars())
    for names in (default, switched_on):
        for slot in _one_filler_slots():
            fillers = [n for n in names if n in REGISTRY.plugins and slot in REGISTRY.plugins[n].slots]
            assert len(fillers) <= 1, (slot, fillers)

"""The kit's static shape: checks named in one list, imports from core only, and a
plugin found only through the core's loader.

Owner: core. Level: 0.
"""
from __future__ import annotations

import ast
import sys
import types
from pathlib import Path

import pytest

import erpclaw_plugin_kit

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = Path(erpclaw_plugin_kit.__file__).resolve().parent


def test_the_checks_are_named_in_one_list_and_sorted_by_number():
    checks = erpclaw_plugin_kit.checks()
    assert [n for n, _, _ in checks] == [1, 2, 3, 4, 5, 6, 7, 8, 9]
    for number, title, run in checks:
        assert isinstance(number, int) and isinstance(title, str) and title
        assert callable(run)


def test_every_check_module_of_the_package_is_in_the_list():
    files = sorted(p.stem for p in PACKAGE.glob("check_*.py"))
    listed = sorted(m.__name__.rpartition(".")[2] for m in erpclaw_plugin_kit.CHECKS)
    assert listed == files


def _planted(name, number):
    module = types.ModuleType(f"erpclaw_plugin_kit.{name}")
    module.NUMBER = number
    module.TITLE = f"planted {name}"
    module.run = lambda target, engine: []
    return module


def test_a_planted_check_module_joins_in_its_place_by_its_number():
    modules = [*erpclaw_plugin_kit.CHECKS, _planted("check_planted", 10)]
    assert [n for n, _, _ in erpclaw_plugin_kit.checks(modules)] == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]


def test_two_modules_with_one_number_refuse():
    with pytest.raises(RuntimeError, match="share number 2"):
        erpclaw_plugin_kit.checks([*erpclaw_plugin_kit.CHECKS, _planted("check_clash", 2)])


def _dynamic_loads(tree: ast.AST) -> list[ast.AST]:
    names = {"import_module", "__import__", "spec_from_file_location", "exec_module", "run_path", "run_module"}
    return [node for node in ast.walk(tree) if isinstance(node, ast.Call) and (
        (isinstance(node.func, ast.Attribute) and node.func.attr in names)
        or (isinstance(node.func, ast.Name) and node.func.id in names))]


def test_code_is_loaded_by_a_computed_name_only_for_the_scenarios():
    for path in sorted(PACKAGE.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if path.name != "target.py":
            assert _dynamic_loads(tree) == [], path.name
            continue
        where = {fn.name for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef) and _dynamic_loads(fn)}
        assert where == {"_module_scenarios", "load_scenarios_file"}


def test_a_named_plugin_is_loaded_through_the_core_loader():
    tree = ast.parse((PACKAGE / "target.py").read_text(encoding="utf-8"))
    functions = {fn.name: fn for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef)}
    calls = {fn: {node.func.id for node in ast.walk(functions[fn])
                  if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
             for fn in ("_from_entry_point", "_with_dependencies")}
    assert "_load_entry_point" in calls["_from_entry_point"]
    assert "_load_entry_point" in calls["_with_dependencies"]
    folder = {node.func.attr for node in ast.walk(functions["_from_folder"])
              if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
    assert "load" in folder


def test_the_kit_imports_only_core_and_the_standard_library():
    roots = set()
    for path in sorted(PACKAGE.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    continue  # the kit's own modules
                roots.add((node.module or "").split(".")[0])
    stdlib = sys.stdlib_module_names
    outside = {r for r in roots if r not in stdlib and r != "erpclaw_core"}
    assert outside == set()
    assert "erpclaw_core" in roots


def test_the_kit_names_no_plugin_package():
    packages = {d.name for d in (ROOT / "plugins").glob("*/src/*") if (d / "__init__.py").is_file()}
    assert packages
    for path in sorted(PACKAGE.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        for pkg in sorted(packages):
            assert pkg not in text, f"{path.name} names {pkg}"

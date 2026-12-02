"""The seed module's own test: no plugin package is imported at its top."""
from __future__ import annotations

import ast
from pathlib import Path


def test_seed_module_imports_no_plugin_at_top():
    path = Path(__file__).resolve().parent / "demo_books.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    roots = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    assert {name for name in roots if name.startswith("erpclaw_") and name != "erpclaw_core"} == set()

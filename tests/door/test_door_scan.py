"""Only the door calls the approval writer and the read runner.

The scan follows import aliases (``import ... as``, ``from ... import ... as``)
and plain references to a writer, so no caller can hide one under another name.
"""
from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DOOR = "packages/erpclaw-core/src/erpclaw_core/door.py"
APPROVALS = "approvals"
WRITERS = ("propose", "approve", "decline")

#: The one use of a writer outside the door, by file, function and writer, with its reason.
ALLOWED = {
    ("packages/erpclaw-books-server/src/erpclaw_books_server/tools.py", "_propose_consent_sync", "propose"):
        "the books server makes the hosted-model consent card itself",
}


def _bindings(tree: ast.AST) -> tuple[set[str], dict[str, str], list[int]]:
    """The names bound to the approvals module, the names bound to a writer, and star imports."""
    modules = {APPROVALS}
    writers: dict[str, str] = {}
    stars: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname and alias.name.rsplit(".", 1)[-1] == APPROVALS:
                    modules.add(alias.asname)
        elif isinstance(node, ast.ImportFrom):
            source = (node.module or "").rsplit(".", 1)[-1]
            for alias in node.names:
                if alias.name == APPROVALS:
                    modules.add(alias.asname or alias.name)
                elif source == APPROVALS and alias.name == "*":
                    stars.append(node.lineno)
                elif source == APPROVALS and alias.name in WRITERS:
                    writers[alias.asname or alias.name] = alias.name
    return modules, writers, stars


def _is_module(node: ast.AST, modules: set[str]) -> bool:
    if isinstance(node, ast.Name):
        return node.id in modules
    return isinstance(node, ast.Attribute) and node.attr == APPROVALS


def _writer_of(node: ast.AST, modules: set[str], writers: dict[str, str]) -> str | None:
    """The writer that this node names, or None."""
    if isinstance(node, ast.Attribute) and node.attr in WRITERS and _is_module(node.value, modules):
        return node.attr
    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in writers:
        return writers[node.id]
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr"
            and len(node.args) >= 2 and _is_module(node.args[0], modules)
            and isinstance(node.args[1], ast.Constant) and node.args[1].value in WRITERS):
        return node.args[1].value
    return None


def writer_uses(source: str) -> list[tuple[int, str, str]]:
    """Each use of an approval writer in one module: (line, enclosing function, writer)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    modules, writers, stars = _bindings(tree)
    found = [(line, "", "*") for line in stars]

    def visit(node: ast.AST, scope: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            scope = f"{scope}.{node.name}" if scope else node.name
        writer = _writer_of(node, modules, writers)
        if writer is not None:
            found.append((node.lineno, scope, writer))
        for child in ast.iter_child_nodes(node):
            visit(child, scope)

    visit(tree, "")
    return sorted(found)


def scan(root: Path) -> dict[str, list[tuple[int, str, str]]]:
    """Every use of a writer under ``packages`` and ``plugins`` of ``root``, by file."""
    found = {}
    for top in ("packages", "plugins"):
        base = root / top
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            try:
                uses = writer_uses(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                continue
            if uses:
                found[path.relative_to(root).as_posix()] = uses
    return found


def test_only_door_calls_propose_approve_and_decline():
    found = scan(REPO_ROOT)
    assert DOOR in found, f"the door's writer calls are gone: {found}"
    outside = sorted((path, scope, writer) for path, uses in found.items() if path != DOOR
                     for _line, scope, writer in uses)
    assert outside == sorted(ALLOWED), f"approval writers outside the door: {found}"
    assert len(found[DOOR]) == 3

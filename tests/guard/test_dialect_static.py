"""Guard: dialect differences live in the dialect module only.

Product code under ``packages/`` and ``plugins/`` (the books server sits
inside ``packages/``) must not branch on the dialect itself, and must not
reach for the PostgreSQL-only query shapes the dialect module replaces:

- a direct dialect test (``<x>.dialect.name`` compared in code);
- a money-sum cast (``func.sum(cast(<money text>, Numeric))``);
- a PostgreSQL insert import (``sqlalchemy.dialects.postgresql.insert``);
- a ``func.convert_to`` call;
- an ``ARRAY`` literal or a ``JSONB`` cast in a query;
- a ``func.unnest`` call, the array pairing the tax read replaced.

The one allowed module is ``dialect.py``. Frozen migration history and
tests never fail this guard. A site may stay exempt by exact file and
construct in the list below; an exemption whose construct is gone fails
as stale, so it comes out when the site itself moves.
"""
from __future__ import annotations

import ast
from pathlib import Path

DIALECT_MODULE = "packages/erpclaw-core/src/erpclaw_core/dialect.py"
SCAN_DIRS = ("packages", "plugins")

# (path, construct) -> why the site stays exempt. Empty: every site
# goes through the dialect module now.
EXEMPTIONS = {}

GUARD_MESSAGE = (
    "Ask the dialect module instead. Do not branch on the dialect, "
    "sum money in SQL, or use a PostgreSQL-only query shape outside it."
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _is_dialect_name(node: ast.AST) -> bool:
    return (isinstance(node, ast.Attribute) and node.attr == "name"
            and isinstance(node.value, ast.Attribute) and node.value.attr == "dialect")


def _is_numeric(node: ast.AST) -> bool:
    return (isinstance(node, ast.Name) and node.id == "Numeric") or \
        (isinstance(node, ast.Attribute) and node.attr == "Numeric")


def _is_cast(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and (
        (isinstance(node.func, ast.Name) and node.func.id == "cast")
        or (isinstance(node.func, ast.Attribute) and node.func.attr == "cast"))


def _constructs(tree: ast.AST) -> list[tuple[int, str]]:
    """(line, construct) for every banned construct in one parsed file."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "sqlalchemy.dialects.postgresql":
            for alias in node.names:
                if alias.name == "insert":
                    found.append((node.lineno, "pg-insert"))
                elif alias.name == "ARRAY":
                    found.append((node.lineno, "pg-array"))
                elif alias.name == "JSONB":
                    found.append((node.lineno, "pg-jsonb"))
        elif isinstance(node, ast.Compare):
            if any(_is_dialect_name(part) for part in [node.left, *node.comparators]):
                found.append((node.lineno, "dialect-test"))
        elif isinstance(node, ast.Name) and node.id in ("ARRAY", "JSONB"):
            found.append((node.lineno, "pg-array" if node.id == "ARRAY" else "pg-jsonb"))
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == "convert_to":
                found.append((node.lineno, "convert_to"))
            if isinstance(func, ast.Attribute) and func.attr == "unnest":
                found.append((node.lineno, "unnest"))
            if isinstance(func, ast.Attribute) and func.attr == "insert" \
                    and isinstance(func.value, ast.Attribute) and func.value.attr == "postgresql":
                found.append((node.lineno, "pg-insert"))
            if isinstance(func, ast.Attribute) and func.attr == "sum":
                for arg in node.args:
                    for sub in ast.walk(arg):
                        if _is_cast(sub) and any(_is_numeric(part) for part in sub.args[1:]):
                            found.append((node.lineno, "money-cast"))
    return found


def scan(root) -> list[tuple[str, int, str]]:
    """Every banned construct under root, as (relative path, line, construct)."""
    root = Path(root)
    found: list[tuple[str, int, str]] = []
    for top in SCAN_DIRS:
        base = root / top
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            rel = path.relative_to(root).as_posix()
            if rel == DIALECT_MODULE or "/migrations/" in rel or path.name == "test_dialect_static.py":
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except (OSError, SyntaxError, UnicodeDecodeError):
                continue
            found.extend((rel, line, construct) for line, construct in _constructs(tree))
    return found


def guard_problems(found: list[tuple[str, int, str]]) -> tuple[list[str], list[str]]:
    """(problems, stale exemptions). Each problem names its file and line."""
    present = {(rel, construct) for rel, _line, construct in found}
    problems = sorted(f"{rel}:{line}: {construct} ({GUARD_MESSAGE})"
                      for rel, line, construct in found if (rel, construct) not in EXEMPTIONS)
    stale = sorted(f"{rel}: {construct} exemption for {why} is stale; remove it"
                   for (rel, construct), why in EXEMPTIONS.items() if (rel, construct) not in present)
    return problems, stale


def test_clean_tree_guard_passes() -> None:
    problems, stale = guard_problems(scan(REPO_ROOT))
    assert problems == [] and stale == [], f"dialect guard: problems={problems} stale={stale}"


def _planted(tmp_path: Path, rel: str, text: str) -> list[str]:
    target = tmp_path / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    problems, _stale = guard_problems(scan(tmp_path))
    return problems


def test_planted_dialect_test_is_found(tmp_path: Path) -> None:
    problems = _planted(tmp_path, "packages/planted/svc.py",
                        "def f(conn):\n    return conn.dialect.name == 'sqlite'\n")
    assert any("packages/planted/svc.py:2: dialect-test" in problem for problem in problems), problems


def test_planted_money_cast_is_found(tmp_path: Path) -> None:
    problems = _planted(tmp_path, "plugins/planted/sums.py",
                        "from sqlalchemy import func, cast, Numeric\n"
                        "q = func.sum(cast(entry.c.debit, Numeric))\n")
    assert any("plugins/planted/sums.py:2: money-cast" in problem for problem in problems), problems


def test_planted_pg_shapes_are_found(tmp_path: Path) -> None:
    _planted(tmp_path, "packages/planted/ins.py",
             "from sqlalchemy.dialects.postgresql import insert as pg_insert\n")
    _planted(tmp_path, "packages/planted/sort.py",
             "from sqlalchemy import func\nq = func.convert_to(t.c.name, 'UTF8')\n")
    _planted(tmp_path, "packages/planted/tax.py",
             "from sqlalchemy.dialects.postgresql import ARRAY, JSONB\nx = cast(c, JSONB)\n")
    _planted(tmp_path, "packages/planted/pairs.py",
             "from sqlalchemy import func\nq = func.unnest(a, b)\n")
    problems, _stale = guard_problems(scan(tmp_path))
    for expected in ("packages/planted/ins.py:1: pg-insert",
                     "packages/planted/sort.py:2: convert_to",
                     "packages/planted/tax.py:1: pg-array",
                     "packages/planted/tax.py:1: pg-jsonb",
                     "packages/planted/tax.py:2: pg-jsonb",
                     "packages/planted/pairs.py:2: unnest"):
        assert any(expected in problem for problem in problems), (expected, problems)


def test_migrations_do_not_fail_the_guard(tmp_path: Path) -> None:
    problems = _planted(tmp_path, "packages/planted/migrations/versions/0001_old.py",
                        "from sqlalchemy.dialects.postgresql import insert as pg_insert\n"
                        "def f(conn):\n    return conn.dialect.name == 'sqlite'\n")
    assert problems == [], problems

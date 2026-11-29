"""Guard: an approved card reaches the books through exactly one commit call."""
from __future__ import annotations

import ast
from pathlib import Path

APPROVALS = "packages/erpclaw-core/src/erpclaw_core/approvals.py"
SCAN_DIRS = ("packages", "plugins", "tools")

REPO_ROOT = Path(__file__).resolve().parents[2]


def commit_calls(root) -> list[tuple[str, int]]:
    """Return (repo-relative path, line) for every ``X.commit(...)`` call with an argument."""
    root = Path(root)
    found: list[tuple[str, int]] = []
    for top in SCAN_DIRS:
        base = root / top
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except (OSError, SyntaxError, UnicodeDecodeError):
                continue
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "commit"
                    and (len(node.args) + len(node.keywords) >= 1)
                ):
                    found.append((path.relative_to(root).as_posix(), node.lineno))
    return sorted(found)


def test_repo_has_single_commit_call_in_approvals() -> None:
    found = commit_calls(REPO_ROOT)
    assert len(found) == 1 and found[0][0] == APPROVALS, (
        f"expected exactly one commit call with arguments in {APPROVALS}, found={found}"
    )


def test_planted_commit_with_args_is_found(tmp_path: Path) -> None:
    target = tmp_path / "packages" / "planted_commit.py"
    target.parent.mkdir(parents=True)
    target.write_text(
        "result = something.commit(ctx, inp, key)\n",
        encoding="utf-8",
    )
    assert commit_calls(tmp_path) == [("packages/planted_commit.py", 1)]


def test_planted_bare_commit_is_not_found(tmp_path: Path) -> None:
    target = tmp_path / "packages" / "planted_bare.py"
    target.parent.mkdir(parents=True)
    target.write_text("conn.commit()\n", encoding="utf-8")
    assert commit_calls(tmp_path) == []

"""A read card shows each figure once above its Details fold.

Patch 11's read card drew the text, then the name and value rows, then the
amounts again under their internal names. Patch 32 draws the text and one
figure list: with name and value rows the rows, with record rows the table;
the amounts list renders only when a read has amounts and no rows and no
table, and then each amount stands under a plain label. The folded block
still holds the full JSON, and the tool result is unchanged: this patch
touches no engine file.

Static checks and the ``bun`` suite of the patch run on a copy of the
pinned source with every patch applied in name order.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from test_chatside_route_header import _resolve_source_dir  # noqa: E402

from _opencode_tree import make_tree, remove_tree  # noqa: E402
from test_books_results import _resolve_bun  # noqa: E402

PATCHES = REPO / "chatside" / "patches"
PATCH = PATCHES / "32-erpclaw-books-figures-once.patch"
PATCHES_README = PATCHES / "README.md"

TOOLS = "packages/session-ui/src/tools"
RESULTS_TS = f"{TOOLS}/erpclaw-books-results.ts"
RESULTS_VIEW = f"{TOOLS}/erpclaw-books-results-view.tsx"
LIST_TEST = f"{TOOLS}/erpclaw-books-list-rows.test.ts"
FIGURES_TEST = f"{TOOLS}/erpclaw-books-figures-once.test.ts"

EXPECTED_BUN_PASS = 7


def _run(argv, **kwargs):
    r = subprocess.run(argv, capture_output=True, text=True, **kwargs)
    assert r.returncode == 0, f"{' '.join(argv)} failed: {r.stderr.strip()}"
    return r


def _patch_files(patch: Path) -> list[str]:
    out = []
    for line in patch.read_text(encoding="utf-8").splitlines():
        if line.startswith("diff --git "):
            parts = line.split(" ")
            assert parts[-1].startswith("b/"), line
            out.append(parts[-1][2:])
    return out


def test_patch_exists_and_changes_only_the_read_card_files():
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    _run(["git", "apply", "--stat", str(PATCH)], cwd=REPO)
    assert sorted(_patch_files(PATCH)) == sorted([RESULTS_TS, RESULTS_VIEW, LIST_TEST, FIGURES_TEST])


def test_the_readme_names_it_after_patch_26():
    assert PATCH.name in PATCHES_README.read_text(encoding="utf-8")
    names = sorted(p.name for p in PATCHES.glob("*.patch"))
    assert names.index(PATCH.name) > names.index("26-erpclaw-due-work-line.patch"), names


def test_only_patches_11_18_and_32_touch_the_read_card():
    touching = sorted(p.name for p in PATCHES.glob("*.patch")
                      if {RESULTS_TS, RESULTS_VIEW} & set(_patch_files(p)))
    # The one-theme patch changes the card's colours only.
    assert touching == ["11-erpclaw-books-results.patch", "18-erpclaw-books-list-rows.patch",
                        PATCH.name, "49-erpclaw-one-theme.patch"], touching


@pytest.fixture(scope="module")
def patched_tree(tmp_path_factory):
    dst = tmp_path_factory.mktemp("opencode-figures-patched") / "src"
    pin = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()
    make_tree(dst, pin)
    patches = sorted(PATCHES.glob("*.patch"), key=lambda p: p.name)
    assert PATCH in patches
    for one in patches:
        _run(["git", "-C", str(dst), "apply", str(one)])
    yield dst
    remove_tree(dst)


def test_amounts_render_only_without_rows_or_a_table(patched_tree):
    """One figure list: rows or table first; amounts only with neither, and
    then under a plain label, never the internal name."""
    view = (patched_tree / RESULTS_VIEW).read_text(encoding="utf-8")
    assert "booksAmountLabel(amount)" in view
    assert 'key: amount.of === "" ? amount.what' not in view
    assert "innerHTML" not in view
    logic = (patched_tree / RESULTS_TS).read_text(encoding="utf-8")
    assert "export function booksAmountLabel(amount: BooksAmount): string {" in logic
    assert 'if (amount.what === "value") return "Total"' in logic
    # The folded block is still the full JSON, as it was.
    assert "details: JSON.stringify({ data, amounts, source: parsed.source ?? null }, null, 2)," in logic
    for mark in ("What was asked", "What ERPClaw returned", ">Details<"):
        assert mark in view, mark


def test_bun_figures_once(patched_tree):
    """The bun suite of patch 32, on the patched tree, with its draws.

    A receivables read draws its text and its five rows once, with no
    amounts beside them and no internal amount name outside the fold; an
    amounts-only read keeps its figures under plain labels; a table read
    draws its table with no amounts beside it; the parsed result is the
    pinned JSON, unchanged. Each draw renders the card with Solid's client
    build, so none may skip.
    """
    bun = _resolve_bun()
    src = _resolve_source_dir()
    if not (src / "node_modules").is_dir():
        pytest.skip("opencode source folder has no installed packages")
    for rel in ["node_modules", *[f"packages/{p}/node_modules"
                                   for p in os.listdir(src / "packages")]]:
        link, target = patched_tree / rel, src / rel
        if target.is_dir() and not link.exists():
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)
    r = subprocess.run(
        [bun, "test", "--conditions=browser",
         "--preload", "./erpclaw-books-list-rows-preload.ts",
         "./erpclaw-books-figures-once.test.ts"],
        cwd=patched_tree / TOOLS, capture_output=True, text=True, timeout=240)
    out = r.stdout + r.stderr
    assert r.returncode == 0, f"bun test failed:\n{out}"
    assert f"{EXPECTED_BUN_PASS} pass" in out, out
    assert "0 fail" in out, out
    assert " skip" not in out, out

"""Each check module's row on the contract page, and each row's module.

The contract page's `## The test kit` part holds one row for each check, with its number and its words; the check
modules found hold the same numbers with the same titles. (Owner: the core; level 3, the contract kit.)
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

import erpclaw_plugin_kit

SECTION = "## The test kit"


def _section(text: str) -> str:
    """The test-kit part of the page, up to the next part."""
    _, _, after = text.partition(SECTION)
    assert after, f"the page holds no {SECTION} part"
    cut = re.search(r"(?m)^## ", after)
    return after[:cut.start() if cut else None]


def _rows(section: str) -> set[int]:
    """The check numbers the part's rows name: a table's first cell, or the words `check N`."""
    numbers = set()
    for line in section.splitlines():
        cells = [cell.strip() for cell in line.strip().split("|")]
        if len(cells) > 2 and cells[1].isdigit():
            numbers.add(int(cells[1]))
    numbers.update(int(n) for n in re.findall(r"(?i)\bcheck ([0-9]{1,2})\b", section))
    return numbers


def _flat(text: str) -> str:
    return " ".join(text.split())


def assert_page_matches(path: Path) -> None:
    """Each module found has its row on the page, and each row a module."""
    section = _section(path.read_text(encoding="utf-8"))
    modules = {number: title for number, title, _ in erpclaw_plugin_kit.checks()}
    rows = _rows(section)
    assert rows == set(modules), \
        f"rows without a module: {sorted(rows - set(modules))}; modules without a row: {sorted(set(modules) - rows)}"
    missing = [title for title in modules.values() if _flat(title) not in _flat(section)]
    assert not missing, f"the page names no row with these words: {missing}"


def _page(rows: list[tuple[int, str]]) -> str:
    body = "\n".join(f"| {number} | {words} |" for number, words in rows)
    return f"# The contract\n\n{SECTION}\n\n| # | Check |\n|---|---|\n{body}\n\n## Next\n\nNothing.\n"


def test_each_module_has_its_row_and_each_row_a_module(tmp_path):
    modules = {number: title for number, title, _ in erpclaw_plugin_kit.checks()}
    path = tmp_path / "contract.md"
    path.write_text(_page(sorted(modules.items())), encoding="utf-8")
    assert_page_matches(path)


def test_a_row_without_a_module_fails(tmp_path):
    modules = {number: title for number, title, _ in erpclaw_plugin_kit.checks()}
    path = tmp_path / "contract.md"
    path.write_text(_page([*sorted(modules.items()), (12, "A twelfth check")]), encoding="utf-8")
    with pytest.raises(AssertionError, match="rows without a module"):
        assert_page_matches(path)


def test_a_module_without_a_row_fails(tmp_path):
    modules = sorted((number, title) for number, title, _ in erpclaw_plugin_kit.checks())
    path = tmp_path / "contract.md"
    path.write_text(_page(modules[1:]), encoding="utf-8")
    with pytest.raises(AssertionError, match="modules without a row"):
        assert_page_matches(path)


def test_the_contract_page_matches_the_kit():
    import importlib.resources as resources

    page = resources.files("erpclaw_core") / "plugin_contract.md"
    if not page.is_file():
        pytest.skip("the contract page is not in this tree")
    assert_page_matches(Path(str(page)))

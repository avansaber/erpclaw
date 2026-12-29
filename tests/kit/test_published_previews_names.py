"""The names of core's `previews` and `units` that our own apps import are published: the import check lists each
one, and the plugin contract page lists the same names. The sales cards take `show_card_rows` from `previews` itself,
not from the sales stock module."""
from __future__ import annotations

import ast
import importlib.resources
from pathlib import Path

from erpclaw_plugin_kit.check_imports import PUBLISHED, helper_rows

ROOT = Path(__file__).resolve().parents[2]
MODULES = ("previews", "units")


def _imported() -> dict[str, set[str]]:
    """Each name that a module of our apps imports from these core modules."""
    found: dict[str, set[str]] = {module: set() for module in MODULES}
    for path in sorted((ROOT / "plugins").glob("*/src/**/*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                parts = node.module.split(".")
                if parts[0] == "erpclaw_core" and len(parts) == 2 and parts[1] in found:
                    found[parts[1]].update(alias.name for alias in node.names)
    return found


def test_every_previews_and_units_name_our_apps_import_is_published():
    for module, names in _imported().items():
        assert names - PUBLISHED[module] == set(), module


def test_the_page_lists_the_published_previews_and_units_names():
    page = importlib.resources.files("erpclaw_core").joinpath("plugin_contract.md").read_text()
    rows = helper_rows(page)
    for module in MODULES:
        assert rows[module] == set(PUBLISHED[module]), module
    for name in ("BudgetRow", "TaxWord", "answer_tax_words", "card_rows_of", "plain_rows", "record_figures",
                 "show_card_rows", "show_tax_words"):
        assert name in rows["previews"]


def test_the_sales_stock_module_no_longer_hands_on_the_card_rows():
    from erpclaw_sales import stock_sales

    assert not hasattr(stock_sales, "show_card_rows")

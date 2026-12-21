"""An app names every other app whose tables its migrations use, in `depends` or in `migrates_after`, so their
migrations run first whatever the apps' names are.

The guard reads each migration's text outside its comments and docstrings. A word that is another app's table counts
as a use, wherever it stands: a migration may build a statement from a name it holds. A word that only looks like a
table is listed below with what it is.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from erpclaw_core import migrate, plugins
from erpclaw_core.db import metadata

# (app, migration file, word) -> why that word there asks for no order
NOT_A_USE = {
    ("purchases", "purchases_0005_orders_receipts.py", "stock_goods_received"): "a posting type",
    ("purchases", "purchases_0007_revaluation_source.py", "stock_goods_received"): "a posting type",
    ("purchases", "purchases_0010_revaluation_undo_source.py", "stock_goods_received"): "a posting type",
    ("quality", "quality_0001_inspections.py", "purchase_receipt"): "a kind of link",
    ("quality", "quality_0002_non_conformances.py", "purchase_receipt"): "a kind of link",
    # The next two read the invoice inside a trigger's body, only when a quote goes back: the migration itself needs no
    # invoice table. Sales depends on sales_quotes, so sales' migrations cannot run first.
    ("sales_quotes", "sq_0002_quote_back_on_cancel.py", "sales_invoice"): "read by a trigger when a quote goes back",
    ("sales_quotes", "sq_0003_quote_back_after_wrap.py", "sales_invoice"): "read by a trigger when a quote goes back",
}


def _table_owners() -> dict[str, str]:
    """Every app table by name: the tables the models hold and each one a revision says it creates (a later revision
    may have dropped it)."""
    owners = {t.name: t.info["owner"] for t in metadata.tables.values() if t.info["owner"] != "core"}
    for name, app in plugins.REGISTRY.plugins.items():
        if app.migrations is not None:
            for script in migrate.branch_scripts(app.migrations):
                owners.update({table: name for table in getattr(script.module, "creates", ())})
    return owners


def _words_and_imports(source: str) -> tuple[list[str], set[str]]:
    """The migration's texts (docstrings left out) and the app packages it imports."""
    tree = ast.parse(source)
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docstrings.add(id(first.value))
    texts, imported = [], set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            texts.append(node.value)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            modules = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            imported.update(m.partition(".")[0].removeprefix("erpclaw_") for m in modules if m.startswith("erpclaw_"))
    return texts, imported - {"core"}


def uses(source: str, owners: dict[str, str], app: str) -> dict[str, str]:
    """{word: the other app whose table it names, or whose package it imports}."""
    texts, imported = _words_and_imports(source)
    words = (word.lower() for text in texts for word in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text))
    found = {word: owners[word] for word in words if word in owners and owners[word] != app}
    found.update({f"erpclaw_{other}": other for other in imported if other != app})
    return found


def undeclared(found: dict[str, str], app) -> dict[str, str]:
    declared = {*app.manifest.depends, *app.migrates_after}
    return {word: other for word, other in found.items() if other not in declared}


def _migrations():
    plugins.load_plugins()
    for name, app in sorted(plugins.REGISTRY.plugins.items()):
        if name != "core" and app.migrations is not None:
            for path in sorted(Path(app.migrations).glob("*.py")):
                yield app, path


def test_each_migration_uses_only_the_tables_of_apps_its_app_declares():
    plugins.load_plugins()
    owners = _table_owners()
    faults, excused = [], set()
    for app, path in _migrations():
        for word, other in undeclared(uses(path.read_text(), owners, app.name), app).items():
            key = (app.name, path.name, word)
            if key in NOT_A_USE:
                excused.add(key)
            else:
                faults.append(f"{app.name}: {path.name} uses {word} of {other}; "
                              f"name {other} in its depends or migrates_after")
    assert faults == []
    assert excused == set(NOT_A_USE), "a listed word is no longer there, or its app is declared now"


@pytest.mark.parametrize("source", [
    'def upgrade():\n    op.execute("SELECT 1 FROM sales_invoice WHERE id = 1")\n',
    'DOCS = {"x": ("purchase_bill", "bill_id")}\n',
    'def upgrade():\n    sa.ForeignKeyConstraint(["company_id"], ["stock_warehouse.company_id"])\n',
    'def upgrade():\n    op.execute(f"ALTER TABLE {schema}.sales_order ADD COLUMN x text")\n',
    'from erpclaw_sales.tables import invoice\n',
    'def upgrade():\n    op.execute("SELECT 1 FROM SALES_INVOICE")\n',
], ids=["a read", "a held name", "a key", "a change", "an import", "upper case"])
def test_the_guard_sees_another_apps_table(source):
    plugins.load_plugins()
    app = plugins.REGISTRY.plugins["bank"]
    assert undeclared(uses(source, _table_owners(), "bank"), app)


def test_the_guard_leaves_comments_docstrings_and_own_tables():
    plugins.load_plugins()
    source = '"""reads sales_invoice"""\n# FROM purchase_bill\ndef upgrade():\n    """the sales_order"""\n' \
             '    op.execute("SELECT 1 FROM bank_statement")\n'
    assert uses(source, _table_owners(), "bank") == {}

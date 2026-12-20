"""The app import and table boundary published by the contract."""
from __future__ import annotations

import ast
import importlib.resources
import sys
from pathlib import Path

import pytest

from erpclaw_plugin_kit import checks
from erpclaw_plugin_kit.check_imports import helper_rows

from service_plugins import manifest

ROOT = Path(__file__).resolve().parents[2]
CORE = "erpclaw_core"


def _page_or_skip() -> str:
    """The checks of the contract page run only where the page is present."""
    page = importlib.resources.files("erpclaw_core").joinpath("plugin_contract.md")
    if not page.is_file():
        pytest.skip("the contract page is not in this copy of the code")
    return page.read_text(encoding="utf-8")


def test_standalone_kit_collects_without_the_page_test(pytester, monkeypatch):
    for other in (ROOT / "tests").glob("test_*.py"):  # the copy must not lean on any top-level test module
        monkeypatch.setitem(sys.modules, other.stem, None)
    suite = pytester.makepyfile(test_kit_standalone_surface=Path(__file__).read_text(encoding="utf-8"))
    result = pytester.runpytest_inprocess("--collect-only", "-q", str(suite))
    assert result.ret == pytest.ExitCode.OK
    result.stdout.fnmatch_lines(["*test_kit_standalone_surface.py::test_kit_check_9_refuses_a_private_core_import*"])


def test_the_page_lists_the_core_helpers():
    """Test 1. Every core module imported by our apps has a public row."""
    page = _page_or_skip()
    modules = helper_rows(page)
    used = set()
    plugins = ROOT / "plugins"
    sources = set(plugins.glob("*/src/**/*.py"))
    assert plugins / "erpclaw-maintenance/src/erpclaw_maintenance/due_work.py" in sources
    for path in sources:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                used.update(a.name.split(".")[1] for a in node.names if a.name.startswith(f"{CORE}."))
            elif isinstance(node, ast.ImportFrom) and not node.level:
                if (node.module or "").startswith(f"{CORE}."):
                    used.add(node.module.split(".")[1])
                elif node.module == CORE:
                    used.update(a.name for a in node.names)
    assert "| `secrets` (email app only) |" in page
    assert used
    assert used <= modules.keys(), sorted(used - modules.keys())


def _findings(tmp_path, source: str, owned=(), *, app="sample") -> list[str]:
    from erpclaw_core.plugins import Plugin
    from erpclaw_plugin_kit.target import Target

    check = next((run for number, _, run in checks() if number == 9), None)
    assert check is not None, "the kit lacks check 9"
    plugin = Plugin(manifest(app, owned_tables=list(owned)), "business-module")
    (tmp_path / "tables.py").write_text(source, encoding="utf-8")
    return check(Target(plugin, package=tmp_path), None)


def test_kit_check_9_refuses_a_private_core_import(tmp_path, monkeypatch):
    """Test 2. Private and unlisted core imports refuse one line each."""
    read_text = Path.read_text

    def exported_read(path, *args, **kwargs):
        if path.name == "plugin_contract.md":
            raise FileNotFoundError(path)
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", exported_read)
    problems = _findings(tmp_path, "from erpclaw_core.contracts import _inline_refs\n")
    assert len(problems) == 1 and "erpclaw_core.contracts._inline_refs" in problems[0]
    problems = _findings(tmp_path, "from erpclaw_core.plugins import REGISTRY\n")
    assert len(problems) == 1 and "erpclaw_core.plugins.REGISTRY" in problems[0]
    for module, name in (("approvals", "approve"), ("approvals", "propose"), ("secrets", "read_secret"),
                         ("secrets", "read_smtp_password"), ("secrets", "binding_store"),
                         ("secrets", "remove_secret_in_commit")):
        problems = _findings(tmp_path, f"from erpclaw_core.{module} import {name}\n")
        assert len(problems) == 1 and f"{module}.{name}" in problems[0]
    assert len(_findings(tmp_path, "from erpclaw_core import secrets")) == 1
    assert len(_findings(tmp_path, "from erpclaw_core.secrets import read_secret", app="email")) == 1
    email_imports = "from erpclaw_core.secrets import binding_store, read_smtp_password, remove_secret_in_commit"
    assert _findings(tmp_path, email_imports, app="email") == []
    assert _findings(tmp_path, "from erpclaw_core.plugins import call_service\n") == []


def test_kit_check_9_refuses_another_apps_table(tmp_path):
    """Test 3. Ownership is checked from the manifest."""
    stmt = 'from erpclaw_core.db import metadata\nTABLE = metadata.tables["sales_invoice"]\n'
    problems = _findings(tmp_path, stmt)
    assert len(problems) == 1 and "sales_invoice" in problems[0]
    assert _findings(tmp_path, stmt.replace("sales_invoice", "sample_entry"), ["sample_entry"]) == []


def test_the_page_lists_no_app_service():
    """Test 8. Core services remain on the page."""
    page = _page_or_skip()
    services = page.split("## Services other apps may call\n", 1)[1].split("\n## ", 1)[0]
    rows = [line.split("`")[1] for line in services.splitlines() if line.startswith("| `")]
    assert rows and all(name.startswith("core.") for name in rows), rows


def test_kit_check_9_sees_the_real_reads(tmp_path):
    """Test 10. Check unloaded tables, lookups through names, helpers and argument defaults, and core attributes."""
    source = """\
from erpclaw_core.db import metadata as md
from erpclaw_core import masters as names, payables
import erpclaw_core.plugins as plugins
EXTERNAL = "purchase_bill"
OWNED = "sample_entry"
def table(name):
    return md.tables.get(name)

def read(dynamic):
    return (
        md.tables["tax_rate"],
        md.tables.get("sales_invoice"),
        table(EXTERNAL),
        md.tables[EXTERNAL],
        names._match,
        payables._supplier,
        plugins.REGISTRY,
        md.tables.get(dynamic),
        table("sample_entry"),
        md.tables["account"],
        plugins.call_service,
    )

def read_with_shadowed_name(OWNED):
    return md.tables[OWNED]
"""
    problems = _findings(tmp_path, source, ["sample_entry"])
    assert len(problems) == 9, problems
    for problem, label in zip(problems, ("tax_rate", "sales_invoice", "purchase_bill", "purchase_bill",
                                         "masters._match", "payables._supplier", "plugins.REGISTRY",
                                         "resolve", "resolve")):
        assert label in problem

    (tmp_path / "reader.py").write_text(
        "from .tables import table as lookup\nread = lookup('tax_rate')\n", encoding="utf-8")
    problems = _findings(tmp_path, source, ["sample_entry"])
    assert any(line.startswith("reader.py:2:") and "tax_rate" in line for line in problems)
    (tmp_path / "reader.py").write_text(
        "from . import tables as book\nread = book.table('account')\n", encoding="utf-8")
    assert not any(line.startswith("reader.py:") for line in _findings(tmp_path, source, ["sample_entry"]))

    (tmp_path / "constants.py").write_text(
        'ACCOUNT = "account"\nINVOICE = "sales_invoice"\n', encoding="utf-8")
    (tmp_path / "reader.py").write_text("""\
from . import constants as keys
from .constants import ACCOUNT as allowed
from erpclaw_core import masters
from erpclaw_core.db import metadata

def read():
    rows = metadata.tables
    names = masters
    rows[allowed]
    rows.get(keys.ACCOUNT)
    rows.get(keys.INVOICE)
    names._match
""", encoding="utf-8")
    problems = [line for line in _findings(tmp_path, source, ["sample_entry"]) if line.startswith("reader.py:")]
    assert problems == ["reader.py:11: table 'sales_invoice' is outside the core and this app's tables",
                        "reader.py:12: private core name erpclaw_core.masters._match"]

    (tmp_path / "reader.py").write_text("""\
from erpclaw_core import masters
from erpclaw_core.db import metadata

def by_default(conn, md=metadata):
    return md.tables["sales_invoice"]

def by_default_key(conn, name=None, *, tables=metadata.tables):
    return tables[name]

def by_default_module(names=masters):
    return names._match

def same_name(metadata=metadata):
    return metadata.tables.get("purchase_bill"), metadata.tables["account"]
""", encoding="utf-8")
    problems = [line for line in _findings(tmp_path, source, ["sample_entry"]) if line.startswith("reader.py:")]
    assert problems == ["reader.py:5: table 'sales_invoice' is outside the core and this app's tables",
                        "reader.py:8: cannot resolve the name of a table",
                        "reader.py:11: private core name erpclaw_core.masters._match",
                        "reader.py:14: table 'purchase_bill' is outside the core and this app's tables"]

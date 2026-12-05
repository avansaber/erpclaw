"""A planted module as a real file: the scan finds it, its contract joins the manifest, the tool areas and
the plugin's contracts (the list the registry loads), and removing the file removes it again.

The file is planted in a test folder that the test adds to the package's search path, never in the source
tree; the test takes the folder back off when it is done.
"""
from __future__ import annotations

import importlib
import sys

import erpclaw_purchases as purchases
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.plugins import _check_declarations, _check_owed_sources

NAME = "zz_planted_orders"

SOURCE = '''"""A planted purchases module, written by the test: one contract, one service, one report and one of each
declaration."""
from types import SimpleNamespace

from erpclaw_core.declarations import AreaDecl, DocumentDecl, DueWork, OwedSource, PostingType, ToolPlace

CONTRACTS = [SimpleNamespace(name="planted_contract", effect="read")]
SERVICES = [SimpleNamespace(name="planted_read", effect="read")]
REPORTS = [SimpleNamespace(name="planted_report")]
DECLARES = {
    "areas": [AreaDecl(key="planted_area", words="planted words", place=10)],
    "tool_areas": {"planted_contract": ToolPlace(area="planted_area", place=10)},
    "series": ["PL"],
    "voucher_types": ["planted_voucher"],
    "posting_types": {"planted_voucher": PostingType(moves="movable")},
    "rights": {"planted_contract": "reverse"},
    "uses": ["core.planted_use"],
    "approval_amounts": ["planted_approval"],
    "documents": [DocumentDecl(kind="planted_kind", series="PL", model="planted_read")],
    "due_work": [DueWork(service="planted_due", batches=[])],
    "owed_sources": [OwedSource("planted_voucher", "payable")],
    "attachment_types": ["planted_doc"],
}
'''


def _planted_source(series: str) -> str:
    """A planted module that declares one contract and one series only, to read the join order by."""
    return ("from types import SimpleNamespace\n"
            "CONTRACTS = [SimpleNamespace(name=\"planted_%s\", effect=\"read\")]\n"
            "DECLARES = {\"series\": [\"%s\"]}\n" % (series.lower(), series))


def _collect_with(folder) -> dict:
    """Today's data joined with the modules planted in the folder, read through a fresh scan."""
    old_path = purchases.__path__
    purchases.__path__ = [str(folder), *old_path]
    try:
        return purchases._collect()
    finally:
        purchases.__path__ = old_path
        for name in [name for name in sys.modules if name.startswith("erpclaw_purchases.zz_")
                     or name.startswith("erpclaw_purchases.aa_")]:
            sys.modules.pop(name, None)


def test_a_planted_module_file_joins_the_manifest_and_its_removal_removes_it(tmp_path):
    (tmp_path / f"{NAME}.py").write_text(SOURCE)
    importlib.invalidate_caches()
    collected = _collect_with(tmp_path)
    assert collected["contracts"][-1].name == "planted_contract"
    assert collected["services"][-1].name == "planted_read"
    assert collected["reports"][-1].name == "planted_report"
    assert collected["areas"][-1].key == "planted_area"
    assert collected["series"][-1] == "PL"
    assert collected["voucher_types"][-1] == "planted_voucher"
    assert collected["attachment_types"][-1] == "planted_doc"
    manifest, plugin = purchases._build(collected)
    assert manifest.contracts["planted_contract"] == "read"
    assert manifest.tool_areas["planted_contract"] == ToolPlace(area="planted_area", place=10)
    assert [s.name for s in manifest.services][-1] == "planted_read"
    assert manifest.reports[-1] == "planted_report"
    # The registry loads a plugin's contracts into its own contracts, so the planted contract among the
    # plugin's is the planted contract on its way to the registry.
    assert [c.name for c in plugin.contracts][-1] == "planted_contract"
    _check_declarations(plugin)
    _check_owed_sources(plugin)
    plain = purchases._collect()
    assert "planted_contract" not in {c.name for c in plain["contracts"]}
    assert "planted_read" not in {s.name for s in plain["services"]}
    assert "planted_report" not in {r.name for r in plain["reports"]}
    assert "planted_area" not in {a.key for a in plain["areas"]}
    assert "PL" not in plain["series"] and "planted_voucher" not in plain["voucher_types"]
    assert "planted_doc" not in plain["attachment_types"]


def test_planted_modules_join_in_name_order(tmp_path):
    (tmp_path / "zz_last.py").write_text(_planted_source("ZZ"))
    (tmp_path / "aa_first.py").write_text(_planted_source("AA"))
    importlib.invalidate_caches()
    collected = _collect_with(tmp_path)
    assert collected["series"].index("AA") < collected["series"].index("ZZ")
    assert [c.name for c in collected["contracts"]].index("planted_aa") < [
        c.name for c in collected["contracts"]].index("planted_zz")

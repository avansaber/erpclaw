"""The warehouse plugin loads, and registration joins each module's parts.

The entry point loads the plugin; the manifest names the four tables, the two series and no voucher type, with
its area and its dependencies on stock and sales. A planted module's contract, service, area, tool place,
series and use join the collected manifest data, and removing the module removes them. A name given twice is
an import error.
"""
from __future__ import annotations

from importlib import metadata
from types import SimpleNamespace

import pytest

import erpclaw_warehouse as warehouse
from erpclaw_core.declarations import AreaDecl, DocumentDecl, ToolPlace
from erpclaw_core.module_registry import Joined, join_modules


def test_entry_point_loads_the_warehouse_plugin():
    entries = [ep for ep in metadata.entry_points(group="erpclaw.plugins") if ep.name == "warehouse"]
    assert len(entries) == 1
    assert entries[0].load() is warehouse.PLUGIN
    assert warehouse.PLUGIN.manifest.name == "warehouse"


def test_manifest_names_the_tables_series_and_dependences():
    manifest = warehouse.MANIFEST
    assert (manifest.name, manifest.version, manifest.distribution) == ("warehouse", "0.0.1", "erpclaw-warehouse")
    assert manifest.tier == "optional"
    assert manifest.plugin_contract == "plugin/5"
    assert manifest.depends == {"stock": ">=0.1.5", "sales": ">=0.0.6"}
    assert [(a.key, a.words, a.place) for a in manifest.areas] == [
        ("warehouse", "pick lists and packages in a warehouse", 76)]
    assert manifest.owned_tables == ["warehouse_pick", "warehouse_pick_line", "warehouse_package",
                                     "warehouse_package_line"]
    assert manifest.series == ["PK", "PKG"]
    assert manifest.voucher_types == []
    assert manifest.contracts == {} and manifest.services == [] and manifest.uses == []
    assert warehouse.PLUGIN.kind == "business-module"
    assert warehouse.PLUGIN.title == "Warehouse"
    assert warehouse.PLUGIN.adds == "Tables for pick lists and packages in a warehouse; no commands."
    assert warehouse.PLUGIN.sends == ""


def test_tables_only_declare_the_warehouse_area():
    joined = warehouse._collect()
    assert [(a.key, a.words, a.place) for a in joined["areas"]] == [
        ("warehouse", "pick lists and packages in a warehouse", 76)]
    assert warehouse.MANIFEST.areas == joined["areas"]
    assert joined["contracts"] == [] and joined["services"] == []
    assert warehouse.SERVICES == []
    assert warehouse.PLUGIN.contracts == [] and warehouse.PLUGIN.services == []
    assert joined["tool_areas"] == {} and joined["series"] == ["PK", "PKG"]
    assert joined["voucher_types"] == [] and joined["posting_types"] == {}
    assert joined["rights"] == {} and joined["uses"] == [] and joined["approval_amounts"] == []
    assert joined["documents"] == []
    assert [table.name for table in warehouse.TABLES] == warehouse.MANIFEST.owned_tables
    assert [(a.key, a.words, a.place)
            for a in join_modules("erpclaw_warehouse").declares["areas"]] == [
        ("warehouse", "pick lists and packages in a warehouse", 76)]


CONTRACT = SimpleNamespace(name="planted_contract", effect="read")
SERVICE = SimpleNamespace(name="planted_service", effect="write")
DECLARES = {
    "areas": [AreaDecl(key="planted_area", words="planted words", place=10)],
    "tool_areas": {"planted_contract": ToolPlace(area="planted_area", place=10)},
    "series": ["PL"],
    "voucher_types": ["planted_voucher"],
    "uses": ["core.planted_use"],
    "documents": [DocumentDecl(kind="planted_kind", series="PL", model="planted_service")],
    "due_work": ["planted_due_work"],
}


def gathered(contracts=(CONTRACT,), services=(SERVICE,), declares=DECLARES):
    """One module's join, as the registry hands it over: its contracts, services and declarations."""
    return Joined(contracts=list(contracts), services=list(services), declares=dict(declares), parts={})


def test_planted_module_joins_and_removal_removes_it():
    collected = warehouse._collect(gathered())
    assert [c.name for c in collected["contracts"]] == ["planted_contract"]
    assert [s.name for s in collected["services"]] == ["planted_service"]
    assert [a.key for a in collected["areas"]] == ["planted_area"]  # the gathered join stands alone
    assert collected["tool_areas"] == {"planted_contract": ToolPlace(area="planted_area", place=10)}
    assert collected["series"] == ["PK", "PKG", "PL"]
    assert collected["voucher_types"] == ["planted_voucher"]
    assert collected["uses"] == ["core.planted_use"]
    assert [d.kind for d in collected["documents"]] == ["planted_kind"]
    assert collected["declares"]["due_work"] == ["planted_due_work"]
    plain = warehouse._collect()
    assert plain["contracts"] == [] and plain["services"] == []
    assert [a.key for a in plain["areas"]] == ["warehouse"]
    assert "planted_contract" not in plain["tool_areas"]
    assert "PL" not in plain["series"] and "planted_voucher" not in plain["voucher_types"]
    assert plain["documents"] == [] and "due_work" not in plain["declares"]


def clash(contracts=(CONTRACT,), services=(SERVICE,), declares=DECLARES) -> None:
    with pytest.raises(ImportError):
        warehouse._collect(gathered(contracts, services, declares))


def test_a_contract_name_given_twice_is_an_import_error():
    clash(contracts=[CONTRACT, SimpleNamespace(name="planted_contract", effect="write")])


def test_a_service_name_given_twice_is_an_import_error():
    clash(services=[SERVICE, SimpleNamespace(name="planted_service", effect="read")])


def test_an_area_key_given_twice_is_an_import_error():
    twice = AreaDecl(key="planted_area", words="planted words", place=10)
    clash(declares={**DECLARES, "areas": [twice, twice]})


def test_a_tool_placed_twice_is_an_import_error(monkeypatch):
    monkeypatch.setattr(warehouse, "_BASE_TOOL_AREAS",
                        {"planted_contract": ToolPlace(area="planted_area", place=10)})
    clash()


def test_a_series_given_twice_is_an_import_error():
    clash(declares={**DECLARES, "series": ["PK"]})


def test_a_voucher_type_given_twice_is_an_import_error():
    clash(declares={**DECLARES, "voucher_types": ["planted_voucher", "planted_voucher"]})


def test_a_use_given_twice_is_an_import_error():
    clash(declares={**DECLARES, "uses": ["core.planted_use", "core.planted_use"]})


def test_a_document_kind_given_twice_is_an_import_error():
    clash(declares={**DECLARES, "documents": [
        DocumentDecl(kind="planted_kind", series="PL", model="planted_service"),
        DocumentDecl(kind="planted_kind", series="PL", model="planted_service")]})

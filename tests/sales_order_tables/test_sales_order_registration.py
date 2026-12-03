"""Registration by module: each module of the sales package joins its contracts, services and declarations.

Today's registrations keep their place and order; what the modules give beyond them follows. A module planted
beside the package's own (in a folder added to the package path for one test, so the package folder never
changes) joins the manifest, the tool areas and the registry, and removing it removes it. A name given twice is
an import error.
"""
from __future__ import annotations

import sys
from dataclasses import replace

import pytest

import erpclaw_sales as sales
from erpclaw_core.declarations import DueWork, ToolPlace
from erpclaw_core.module_registry import Joined, join_modules
from erpclaw_core.plugins import REGISTRY, Registry, load_plugins

PLANTED = "erpclaw_sales.zz_planted_probe"
CONTRACT = "list_planted_probe"
SERVICE = "planted_probe_count"
USE = "stock.list_warehouses?"
PLACE = ToolPlace(area="quotes_orders", place=900)
BODY = '''"""A module planted beside the sales modules."""
from erpclaw_core.contracts import Contract, Input, Result, Service, ServiceModel
from erpclaw_core.declarations import ToolPlace


class PlantedIn(Input):
    pass


def run_planted(ctx, inp):
    return Result("Nothing planted.", {})


class CountIn(ServiceModel):
    pass


class CountOut(ServiceModel):
    count: int


def count(ctx, inp):
    return {"count": 0}


CONTRACTS = [Contract("list_planted_probe", "sales", "read", "A planted read.", PlantedIn, run=run_planted,
                      amounts=())]
SERVICES = [Service("planted_probe_count", "read", CountIn, CountOut, count)]
DECLARES = {"tool_areas": {"list_planted_probe": ToolPlace(area="quotes_orders", place=900)},
            "uses": ["stock.list_warehouses?"]}
'''


def _modules() -> Joined:
    return join_modules("erpclaw_sales", registered=sales._SHARED_SERVICES, parts=sales._PARTS)


def _built():
    """The manifest and plugin the package builds now, with what the loader sets on the loaded plugin."""
    collected = sales._collect()
    manifest = sales._manifest(collected)
    plugin = sales._plugin(manifest, collected)
    loaded = REGISTRY.plugins["sales"]
    plugin.artifact_digest, plugin.migrations = loaded.artifact_digest, loaded.migrations
    return manifest, plugin


def test_today_registrations_keep_their_place_and_the_modules_follow():
    names = [c.name for c in sales.PLUGIN.contracts]
    assert len(names) == len(set(names))
    assert sales.MANIFEST.contracts == {c.name: c.effect for c in sales.PLUGIN.contracts}
    today = list(sales._BASE_CONTRACT_EFFECTS)
    assert list(sales.MANIFEST.contracts)[:len(today)] == today
    assert set(names[:len(today)]) == set(today)
    found = _modules()
    by_name = {c.name: c for c in sales.PLUGIN.contracts}
    for contract in found.contracts:
        assert by_name[contract.name] is contract
    joined = [c.name for c in found.contracts if c.name not in sales._BASE_CONTRACT_EFFECTS]
    assert names[len(today):] == joined
    services = [sv.name for sv in sales.PLUGIN.services]
    assert len(services) == len(set(services))
    assert [sv.name for sv in sales.MANIFEST.services] == services
    assert {sv.name for sv in found.services} <= set(services)
    for key, places in found.declares.get("tool_areas", {}).items():
        assert sales.MANIFEST.tool_areas[key] == ToolPlace(area=places.area, place=places.place)
    for kind in found.declares.get("due_work", ()):
        assert DueWork(service=kind.service, batches=list(kind.batches)) in sales.MANIFEST.due_work
    assert set(sales.MANIFEST.tool_areas) == set(sales.MANIFEST.contracts)
    assert "sales_order_revision" in sales.MANIFEST.owned_tables


def test_a_planted_module_joins_and_removing_it_removes_it(tmp_path, monkeypatch):
    load_plugins()
    planted = tmp_path / "zz_planted_probe.py"  # sorts after every real module, so it joins last
    planted.write_text(BODY, encoding="utf-8")
    monkeypatch.setattr(sales, "__path__", [*sales.__path__, str(tmp_path)])
    try:
        manifest, plugin = _built()
        assert manifest.contracts[CONTRACT] == "read"
        assert [c.name for c in plugin.contracts][-1] == CONTRACT
        assert manifest.tool_areas[CONTRACT] == PLACE
        assert USE in manifest.uses
        assert [sv.name for sv in manifest.services][-1] == SERVICE
        assert [sv.name for sv in plugin.services][-1] == SERVICE
        registry = Registry()
        registry.fill([plugin if p.name == "sales" else p for p in REGISTRY.plugins.values()])
        assert registry.contract_plugin[CONTRACT] == "sales"
        assert registry.contracts[CONTRACT].name == CONTRACT
        assert f"sales.{SERVICE}" in registry.services
    finally:
        planted.unlink()
        sys.modules.pop(PLANTED, None)
    manifest, plugin = _built()
    assert CONTRACT not in manifest.contracts and CONTRACT not in manifest.tool_areas
    assert USE not in manifest.uses
    assert SERVICE not in {sv.name for sv in manifest.services}
    assert manifest == sales.MANIFEST
    assert [c.name for c in plugin.contracts] == [c.name for c in sales.PLUGIN.contracts]
    registry = Registry()
    registry.fill([plugin if p.name == "sales" else p for p in REGISTRY.plugins.values()])
    assert CONTRACT not in registry.contracts and CONTRACT not in registry.contract_plugin
    assert f"sales.{SERVICE}" not in registry.services


def _today_and(contracts=(), services=(), declares=None) -> Joined:
    """Today's join with one more module's parts: its contracts, services and DECLARES."""
    found = _modules()
    joined = {key: (dict(value) if isinstance(value, dict) else list(value))
              for key, value in found.declares.items()}
    for key, value in (declares or {}).items():
        if isinstance(value, dict):
            joined[key] = {**joined.get(key, {}), **value}
        else:
            joined[key] = [*joined.get(key, []), *value]
    parts = dict(found.parts, CONTRACTS=[*found.contracts, *contracts], SERVICES=[*found.services, *services])
    return Joined(contracts=parts["CONTRACTS"], services=parts["SERVICES"], declares=joined, parts=parts)


def _refused(**given) -> None:
    with pytest.raises(ImportError):
        sales._collect(_today_and(**given))


def test_a_contract_name_registered_today_is_an_import_error():
    _refused(contracts=[replace(sales.PLUGIN.contracts[0])])


def test_a_service_name_registered_today_is_an_import_error():
    _refused(services=[replace(sales.PLUGIN.services[0])])


def test_a_tool_placed_twice_is_an_import_error():
    _refused(declares={"tool_areas": {sales.PLUGIN.contracts[0].name: PLACE}})


def test_a_series_given_twice_is_an_import_error():
    _refused(declares={"series": [sales.MANIFEST.series[0]]})


def test_a_due_work_kind_given_twice_is_an_import_error():
    _refused(declares={"due_work": [DueWork(service=sales.MANIFEST.due_work[0].service)]})


def test_a_use_given_twice_is_an_import_error():
    _refused(declares={"uses": [USE, USE]})

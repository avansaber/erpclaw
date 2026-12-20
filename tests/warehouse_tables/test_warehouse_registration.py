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

# The bin module's four tools, their places in the warehouse area, and the stock services they call.
BINS = {"add_bin": "write", "rename_bin": "write", "move_between_bins": "write", "get_bin_stock": "read"}
BIN_PLACES = {"add_bin": ToolPlace(area="warehouse", place=10), "rename_bin": ToolPlace(area="warehouse", place=20),
              "move_between_bins": ToolPlace(area="warehouse", place=30),
              "get_bin_stock": ToolPlace(area="warehouse", place=40)}
BIN_USES = ["stock.list_warehouses", "stock.find_bin", "stock.bin_quantities", "stock.preview_bin_move",
            "stock.move_bin_stock", "stock.preview_make_bin", "stock.make_bin", "stock.preview_change_bin",
            "stock.change_bin"]
# The pick module's three tools after the bin module's, their places, and the further services they call.
PICKS = {"make_pick_list": "write", "cancel_pick_list": "write", "get_pick_list": "read"}
PICK_PLACES = {"make_pick_list": ToolPlace(area="warehouse", place=50),
               "cancel_pick_list": ToolPlace(area="warehouse", place=70),
               "get_pick_list": ToolPlace(area="warehouse", place=80)}
PICK_USES = ["stock.free_quantity", "stock.lots_on_hand", "stock.serials_on_hand", "sales.undelivered_lines",
             "sales.order_by_number"]
# The confirm module, between the two by module name: its tool, its place, and the two services a delivery calls.
CONFIRM = {"confirm_pick": "write"}
CONFIRM_PLACES = {"confirm_pick": ToolPlace(area="warehouse", place=60)}
CONFIRM_SERVICES = [("pick_for_delivery", "read"), ("finish_pick", "write")]
CONFIRM_USES = ["stock.resolve_barcode"]
# The label module, between the confirm and packing modules by module name: its read, its place and its services.
LABELS = {"get_labels": "read"}
LABEL_PLACES = {"get_labels": ToolPlace(area="warehouse", place=110)}
LABEL_USES = ["stock.goods_receipts", "stock.item_barcodes", "stock.warehouse_bins"]
USES = BIN_USES + CONFIRM_USES + LABEL_USES
# The documents module, between the confirm and packing modules by module name: its two document models.
DOCUMENT_SERVICES = [("pick_list_model", "read"), ("packing_slip_model", "read")]
DOCUMENTS = [DocumentDecl(kind="pick_list", series="PK", model="pick_list_model"),
             DocumentDecl(kind="packing_slip", series="PKG", model="packing_slip_model")]
# The packing module, after the confirm module by module name: its two tools and their places.
PACKING = {"pack_pick": "write", "get_packing_slip": "read"}
PACKING_PLACES = {"pack_pick": ToolPlace(area="warehouse", place=90),
                  "get_packing_slip": ToolPlace(area="warehouse", place=100)}
PACKING_SERVICES = [("package_by_barcode", "read")]
USES = USES + PICK_USES


def test_entry_point_loads_the_warehouse_plugin():
    entries = [ep for ep in metadata.entry_points(group="erpclaw.plugins") if ep.name == "warehouse"]
    assert len(entries) == 1
    assert entries[0].load() is warehouse.PLUGIN
    assert warehouse.PLUGIN.manifest.name == "warehouse"


def test_manifest_names_the_tables_series_and_dependences():
    manifest = warehouse.MANIFEST
    assert (manifest.name, manifest.version, manifest.distribution) == ("warehouse", "0.0.1", "erpclaw-warehouse")
    assert manifest.tier == "optional"
    assert manifest.plugin_contract == "plugin/6"
    assert manifest.depends == {"stock": ">=0.1.5", "sales": ">=0.0.6"}
    assert [(a.key, a.words, a.place) for a in manifest.areas] == [
        ("warehouse", "pick lists and packages in a warehouse", 76)]
    assert manifest.owned_tables == ["warehouse_pick", "warehouse_pick_line", "warehouse_package",
                                     "warehouse_package_line"]
    assert manifest.series == ["PK", "PKG"]
    assert manifest.voucher_types == []
    assert manifest.contracts == BINS | CONFIRM | LABELS | PACKING | PICKS and manifest.uses == USES
    assert [(s.name, s.effect) for s in manifest.services] == CONFIRM_SERVICES + DOCUMENT_SERVICES + PACKING_SERVICES
    assert manifest.documents == DOCUMENTS
    assert warehouse.PLUGIN.kind == "business-module"
    assert warehouse.PLUGIN.title == "Warehouse"
    assert warehouse.PLUGIN.adds == "Bins, pick lists, packing and labels in a warehouse."
    assert warehouse.PLUGIN.sends == ""


def test_tables_only_declare_the_warehouse_area():
    joined = warehouse._collect()
    assert [(a.key, a.words, a.place) for a in joined["areas"]] == [
        ("warehouse", "pick lists and packages in a warehouse", 76)]
    assert warehouse.MANIFEST.areas == joined["areas"]
    assert [c.name for c in joined["contracts"]] == [*BINS, *CONFIRM, *LABELS, *PACKING, *PICKS]
    assert [(s.name, s.effect) for s in joined["services"]] == CONFIRM_SERVICES + DOCUMENT_SERVICES + PACKING_SERVICES
    assert warehouse.SERVICES == joined["services"]
    assert warehouse.PLUGIN.contracts == joined["contracts"] and warehouse.PLUGIN.services == joined["services"]
    assert joined["tool_areas"] == BIN_PLACES | CONFIRM_PLACES | LABEL_PLACES | PACKING_PLACES | PICK_PLACES
    assert joined["series"] == ["PK", "PKG"]
    assert joined["voucher_types"] == [] and joined["posting_types"] == {}
    assert joined["rights"] == {} and joined["uses"] == USES and joined["approval_amounts"] == []
    assert joined["documents"] == DOCUMENTS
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
    assert [c.name for c in plain["contracts"]] == [*BINS, *CONFIRM, *LABELS, *PACKING, *PICKS]
    assert [(s.name, s.effect) for s in plain["services"]] == CONFIRM_SERVICES + DOCUMENT_SERVICES + PACKING_SERVICES
    assert [a.key for a in plain["areas"]] == ["warehouse"]
    assert "planted_contract" not in plain["tool_areas"]
    assert plain["tool_areas"] == BIN_PLACES | CONFIRM_PLACES | LABEL_PLACES | PACKING_PLACES | PICK_PLACES
    assert "PL" not in plain["series"] and "planted_voucher" not in plain["voucher_types"]
    assert plain["documents"] == DOCUMENTS and "due_work" not in plain["declares"]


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

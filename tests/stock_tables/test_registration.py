"""Registration by module: a module that defines DECLARES joins its contracts, services and declarations.

Today's inventory joins unchanged. A planted module's contract, service, series, area place and document join
the collected manifest data, and removing the module removes them. A name given twice is an import error.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import erpclaw_stock as stock
from erpclaw_core.declarations import AreaDecl, DocumentDecl, ToolPlace
from erpclaw_core.module_registry import Joined, join_modules

KNOWN_SERVICES = {"plan_position_stock", "write_position_stock", "preview_opening_stock",
                  "make_opening_stock", "stock_on_hand", "choose_warehouse",
                  "preview_issue", "issue", "preview_return", "return_in", "preview_reverse", "reverse_movements",
                  "list_warehouses", "preview_create_warehouse", "create_warehouse", "preview_make_stock_item",
                  "make_stock_item", "voucher_numbers", "preview_receive", "receive_in", "preview_return_out",
                  "return_out", "goods_receipts"}
KNOWN_CONTRACTS = {"record_opening_stock": "write", "write_off_stock": "write", "record_stock_count": "write",
                   "cancel_stock_movement": "write", "reverse_goods_received": "write",
                   "record_goods_received": "write"}
# The barcode module's two contracts and their places; first in name order.
BARCODES = {"add_barcode": "write", "remove_barcode": "write"}
BARCODE_PLACES = {"add_barcode": ToolPlace(area="stock_setup", place=70),
                  "remove_barcode": ToolPlace(area="stock_setup", place=80)}
# The catalog module's two contracts and their places; it comes before the store requests module in name order.
CATALOG = {"set_item_category": "write", "list_catalog": "read"}
CATALOG_PLACES = {"set_item_category": ToolPlace(area="stock", place=100),
                  "list_catalog": ToolPlace(area="stock", place=110)}
# The warehouse module's three contracts, the set-up area it opens and their places; last in name order.
WAREHOUSES = {"add_warehouse": "write", "change_warehouse": "write", "list_warehouses": "read"}
WAREHOUSE_AREA = AreaDecl(key="stock_setup", words="warehouses, barcodes, item categories and the catalog; "
                                                  "stock by item, warehouse, lot and serial", place=74)
WAREHOUSE_PLACES = {"add_warehouse": ToolPlace(area="stock_setup", place=10),
                    "change_warehouse": ToolPlace(area="stock_setup", place=20),
                    "list_warehouses": ToolPlace(area="stock_setup", place=30)}


def test_no_module_declares_anything_today():
    found = join_modules("erpclaw_stock")
    # The barcode, catalog, store requests and warehouse modules declare their contracts, an area, a series and
    # places; the reservations module declares two series, a voucher type and a posting type; the lot module declares
    # its series.
    assert {c.name: c.effect for c in found.contracts} == BARCODES | CATALOG | {
        "request_stock": "write", "get_stock_request": "read"} | WAREHOUSES
    assert found.services == []
    assert set(found.declares) == {"areas", "series", "voucher_types", "posting_types", "tool_areas"}
    assert found.declares["areas"] == [WAREHOUSE_AREA]
    assert found.declares["series"] == ["RSV", "LC", "LOT", "REQ"]
    assert found.declares["voucher_types"] == ["stock_landed_cost"]
    assert list(found.declares["posting_types"]) == ["stock_landed_cost"]
    assert found.declares["tool_areas"] == BARCODE_PLACES | CATALOG_PLACES | {
        "request_stock": ToolPlace(area="stock", place=80),
        "get_stock_request": ToolPlace(area="stock", place=90)} | WAREHOUSE_PLACES


def test_today_inventory_joins_unchanged():
    collected = stock._collect()
    requests = {"request_stock": "write", "get_stock_request": "read"}
    places = {"request_stock": ToolPlace(area="stock", place=80),
              "get_stock_request": ToolPlace(area="stock", place=90)}
    assert [s.name for s in collected["services"]] == [s.name for s in stock._BASE_SERVICES]
    assert {s.name for s in stock.SERVICES} == KNOWN_SERVICES
    assert [c.name for c in collected["contracts"]] == [c.name for c in stock._BASE_CONTRACTS] + list(
        BARCODES) + list(CATALOG) + list(requests) + list(WAREHOUSES)
    assert {c.name: c.effect for c in collected["contracts"]} == KNOWN_CONTRACTS | BARCODES | CATALOG | requests | WAREHOUSES
    assert stock.MANIFEST.contracts == {c.name: c.effect for c in collected["contracts"]}
    assert [(s.name, s.effect) for s in stock.MANIFEST.services] == [
        (s.name, s.effect) for s in stock.SERVICES]
    assert [c.name for c in stock.PLUGIN.contracts] == [c.name for c in collected["contracts"]]
    assert stock.PLUGIN.services == stock.SERVICES
    assert stock.MANIFEST.areas == collected["areas"] == list(stock._BASE_AREAS) + [WAREHOUSE_AREA]
    assert stock.MANIFEST.tool_areas == collected["tool_areas"] == (
        stock._BASE_TOOL_AREAS | BARCODE_PLACES | CATALOG_PLACES | places | WAREHOUSE_PLACES)
    assert stock.MANIFEST.series == collected["series"] == ["SC", "GR", "OS", "SW", "RSV", "LC", "LOT", "REQ"]
    assert stock.MANIFEST.voucher_types == collected["voucher_types"] == [
        *stock._BASE_VOUCHER_TYPES, "stock_landed_cost"]
    assert stock.MANIFEST.posting_types == collected["posting_types"]
    assert set(stock.MANIFEST.posting_types) == set(stock._BASE_POSTING_TYPES) | {"stock_landed_cost"}
    for _key, _value in stock._BASE_POSTING_TYPES.items():
        assert stock.MANIFEST.posting_types[_key] == _value
    assert stock.MANIFEST.rights == collected["rights"] == stock._BASE_RIGHTS
    assert stock.MANIFEST.uses == collected["uses"] == []
    assert stock.MANIFEST.approval_amounts == collected["approval_amounts"] == []
    assert stock.MANIFEST.documents == collected["documents"] == []
    assert stock.MANIFEST.version == "0.1.5"
    assert stock.MANIFEST.owned_tables == [table.name for table in stock.TABLES]
    assert len(stock.MANIFEST.owned_tables) >= 19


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
    collected = stock._collect(gathered())
    assert collected["contracts"][-1].name == "planted_contract"
    assert collected["services"][-1].name == "planted_service"
    assert {c.name: c.effect for c in collected["contracts"]} == KNOWN_CONTRACTS | {
        "planted_contract": "read"}
    assert {s.name for s in collected["services"]} == KNOWN_SERVICES | {"planted_service"}
    assert collected["areas"][-1].key == "planted_area"
    assert collected["tool_areas"]["planted_contract"] == ToolPlace(area="planted_area", place=10)
    assert collected["series"][-1] == "PL"
    assert collected["voucher_types"][-1] == "planted_voucher"
    assert collected["uses"][-1] == "core.planted_use"
    assert [d.kind for d in collected["documents"]] == ["planted_kind"]
    assert collected["declares"]["due_work"] == ["planted_due_work"]
    assert collected["declares"]["series"] == ["PL"]
    plain = stock._collect()
    assert {c.name for c in plain["contracts"]} == set(KNOWN_CONTRACTS) | set(BARCODES) | set(CATALOG) | {
        "request_stock", "get_stock_request"} | set(WAREHOUSES)
    assert {s.name for s in plain["services"]} == KNOWN_SERVICES
    assert "planted_contract" not in plain["tool_areas"]
    assert "PL" not in plain["series"] and "planted_voucher" not in plain["voucher_types"]
    assert plain["documents"] == [] and "due_work" not in plain["declares"]


def clash(contracts=(CONTRACT,), services=(SERVICE,), declares=DECLARES) -> None:
    with pytest.raises(ImportError):
        stock._collect(gathered(contracts, services, declares))


def test_a_contract_name_given_twice_is_an_import_error():
    clash(contracts=[SimpleNamespace(name="record_opening_stock", effect="write")])


def test_a_service_name_given_twice_is_an_import_error():
    clash(services=[SimpleNamespace(name="issue", effect="write")])


def test_an_area_key_given_twice_is_an_import_error():
    clash(declares={**DECLARES, "areas": [AreaDecl(key="stock", words="other words", place=5)]})


def test_a_tool_placed_twice_is_an_import_error():
    clash(declares={**DECLARES,
                    "tool_areas": {"write_off_stock": ToolPlace(area="planted_area", place=10)}})


def test_a_series_given_twice_is_an_import_error():
    clash(declares={**DECLARES, "series": ["SC"]})


def test_a_voucher_type_given_twice_is_an_import_error():
    clash(declares={**DECLARES, "voucher_types": ["stock_receipt"]})


def test_a_use_given_twice_is_an_import_error():
    clash(declares={**DECLARES, "uses": ["core.planted_use", "core.planted_use"]})


def test_a_document_kind_given_twice_is_an_import_error():
    clash(declares={**DECLARES, "documents": [
        DocumentDecl(kind="planted_kind", series="PL", model="planted_service"),
        DocumentDecl(kind="planted_kind", series="PL", model="planted_service")]})

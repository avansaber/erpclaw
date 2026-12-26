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
                  "make_opening_stock", "stock_on_hand", "stock_items", "choose_warehouse",
                  "preview_issue", "issue", "preview_return", "return_in", "returnable", "preview_reverse", "reverse_movements",
                  "list_warehouses", "preview_create_warehouse", "create_warehouse", "preview_make_stock_item",
                  "make_stock_item", "voucher_numbers", "preview_receive", "receive_in", "preview_return_out",
                  "return_out", "goods_receipts", "receipt_of_voucher", "move_note_model", "entry_marks"}
KNOWN_CONTRACTS = {"record_opening_stock": "write", "write_off_stock": "write", "record_stock_count": "write",
                   "cancel_stock_movement": "write", "reverse_goods_received": "write",
                   "record_goods_received": "write"}
# The barcode module's two contracts and their places; first in name order.
BARCODES = {"add_barcode": "write", "remove_barcode": "write"}
BARCODE_PLACES = {"add_barcode": ToolPlace(area="stock_setup", place=70),
                  "remove_barcode": ToolPlace(area="stock_setup", place=80)}
# The catalog module's two contracts and their places; it comes before the move modules in name order.
CATALOG = {"set_item_category": "write", "list_catalog": "read"}
CATALOG_PLACES = {"set_item_category": ToolPlace(area="stock", place=100),
                  "list_catalog": ToolPlace(area="stock", place=110)}
# The count plan module's contract, the counts area it opens, its series and its place; between the catalog
# and the move module in name order. The count sheet module's read service and document join with it.
COUNT_PLANS = {"plan_stock_count": "write"}
COUNT_PLAN_AREA = AreaDecl(key="stock_counts", words="stock counts: count plans, count sheets, stock value "
                                                     "against the ledger", place=72)
COUNT_PLAN_PLACES = {"plan_stock_count": ToolPlace(area="stock_counts", place=20)}
# The count sheet module's contract, its approval amount and its place; after the count plan module in name order.
COUNT_SHEET_WRITE = {"record_count_sheet": "write"}
COUNT_SHEET_WRITE_PLACES = {"record_count_sheet": ToolPlace(area="stock_counts", place=30)}
COUNT_SHEET = DocumentDecl(kind="count_sheet", series="CP", model="count_sheet_model")
# The default bin module's contract and its place; after the count sheet module in name order.
DEFAULT_BIN = {"set_default_bin": "write"}
DEFAULT_BIN_PLACES = {"set_default_bin": ToolPlace(area="stock", place=140)}
# The landed-cost module's two contracts, its approval amount, its use of the purchases bill-lines
# service and their places; between the count sheet and the move modules in name order.
LANDED = {"add_landed_cost": "write", "list_landed_costs": "read"}
LANDED_PLACES = {"add_landed_cost": ToolPlace(area="stock", place=1200),
                 "list_landed_costs": ToolPlace(area="stock", place=1210)}
# The landed-cost reversal module's contract, its place, its right and its approval amount; after the
# landed-cost module in name order.
LANDED_REVERSAL = {"reverse_landed_cost": "write"}
LANDED_REVERSAL_PLACES = {"reverse_landed_cost": ToolPlace(area="stock", place=1220)}
LANDED_REVERSAL_RIGHTS = {"reverse_landed_cost": "reverse"}
# The move module's contract and its place, between the count plans and the store requests in name order;
# the move note module's document, after it in name order.
MOVES = {"move_stock": "write"}
MOVE_PLACES = {"move_stock": ToolPlace(area="stock", place=70)}
MOVE_DOCUMENTS = [DocumentDecl(kind="stock_move", series="MV", model="move_note_model")]
# The reservations module's two contracts and their places, after the move note module in name order; its read
# service joins after the move note module's.
RESERVATIONS = {"reserve_stock": "write", "release_reservation": "write"}
RESERVATION_PLACES = {"reserve_stock": ToolPlace(area="stock", place=120),
                      "release_reservation": ToolPlace(area="stock", place=130)}
# The warehouse module's three contracts, the set-up area it opens and their places; last in name order.
WAREHOUSES = {"add_warehouse": "write", "change_warehouse": "write", "list_warehouses": "read"}
WAREHOUSE_AREA = AreaDecl(key="stock_setup", words="warehouses, barcodes, item categories and the catalog; "
                                                  "stock by item, warehouse, lot and serial", place=74)
WAREHOUSE_PLACES = {"add_warehouse": ToolPlace(area="stock_setup", place=10),
                    "change_warehouse": ToolPlace(area="stock_setup", place=20),
                    "list_warehouses": ToolPlace(area="stock_setup", place=30)}
# The stock view module's two read contracts and their places; after the store requests module in name order.
STOCK_VIEWS = {"list_stock": "read", "stock_vs_books": "read"}
STOCK_VIEW_PLACES = {"list_stock": ToolPlace(area="stock_setup", place=40),
                     "stock_vs_books": ToolPlace(area="stock_counts", place=40)}
# The trace module's two read contracts and their places; after the store requests module in name order.
TRACES = {"trace_lot": "read", "get_serial": "read"}
TRACE_PLACES = {"trace_lot": ToolPlace(area="stock_setup", place=50),
                "get_serial": ToolPlace(area="stock_setup", place=60)}
# The bin module's read and write services, after the barcode service module in name order; no contract.
BIN_SERVICES = ["find_bin", "bin_quantities", "preview_bin_move", "move_bin_stock", "preview_make_bin", "make_bin",
                "preview_change_bin", "change_bin", "warehouse_bins"]
# The lot services module's two read services, after the expiry watch module in name order; no contract.
LOT_SERVICES = ["lots_on_hand", "serials_on_hand"]
# The serial services module's two read services, after the reservations module in name order; no contract.
SERIAL_SERVICES = ["serial_status", "voucher_serials"]
# The kit services module's six services, after the item barcode module in name order; no contract.
KIT_SERVICES = ["consume", "preview_consume", "receive_at_value", "preview_receive_at_value", "reverse_consumed",
                "preview_reverse_consumed"]


def test_no_module_declares_anything_today():
    found = join_modules("erpclaw_stock")
    # The barcode, catalog, count plan, count sheet, default bin, landed-cost, move, store requests and warehouse
    # modules declare their contracts, areas, series and places; the count sheet, landed-cost and move modules
    # also declare approval amounts; the landed-cost module also declares its purchases use; the move module
    # also declares a voucher type and a posting type; the count sheet document and move note modules declare
    # their read services and documents; the barcode service, item barcode and landed-cost modules declare their read services; the bin module its read and write services; the kit services module its six services; the lot services module its two read services; the serial services module its two read services; the reservations module declares two series, a voucher type and a
    # posting type; the lot module declares its series.
    assert {c.name: c.effect for c in found.contracts} == BARCODES | CATALOG | COUNT_PLANS | COUNT_SHEET_WRITE | DEFAULT_BIN | LANDED | LANDED_REVERSAL | MOVES | RESERVATIONS | {
        "request_stock": "write", "get_stock_request": "read"} | STOCK_VIEWS | TRACES | WAREHOUSES
    assert [s.name for s in found.services] == ["resolve_barcode", *BIN_SERVICES, "count_sheet_model", "stock_outflow", "due_work", "item_barcodes",
                                                      *KIT_SERVICES, "landed_costs_of_bill", *LOT_SERVICES, "move_note_model",
                                                      "receipt_warehouse", "free_quantity", "open_reservations", *SERIAL_SERVICES]
    assert set(found.declares) == {"areas", "series", "voucher_types", "posting_types", "tool_areas",
                                   "approval_amounts", "documents", "due_work", "uses", "rights"}
    assert found.declares["areas"] == [COUNT_PLAN_AREA, WAREHOUSE_AREA]
    assert found.declares["series"] == ["CP", "RSV", "LC", "LOT", "MV", "REQ"]
    assert found.declares["voucher_types"] == ["stock_landed_cost", "stock_landed_cost_moved", "stock_move"]
    assert list(found.declares["posting_types"]) == ["stock_landed_cost", "stock_landed_cost_moved", "stock_move"]
    assert found.declares["tool_areas"] == BARCODE_PLACES | CATALOG_PLACES | COUNT_PLAN_PLACES | COUNT_SHEET_WRITE_PLACES | DEFAULT_BIN_PLACES | LANDED_PLACES | LANDED_REVERSAL_PLACES | MOVE_PLACES | RESERVATION_PLACES | {
        "request_stock": ToolPlace(area="stock", place=80),
        "get_stock_request": ToolPlace(area="stock", place=90)} | STOCK_VIEW_PLACES | TRACE_PLACES | WAREHOUSE_PLACES
    assert found.declares["approval_amounts"] == ["record_count_sheet", "add_landed_cost", "reverse_landed_cost",
                                                  "move_stock"]
    assert found.declares["rights"] == LANDED_REVERSAL_RIGHTS
    assert found.declares["documents"] == [COUNT_SHEET] + MOVE_DOCUMENTS


def test_today_inventory_joins_unchanged():
    collected = stock._collect()
    requests = {"request_stock": "write", "get_stock_request": "read"}
    places = {"request_stock": ToolPlace(area="stock", place=80),
              "get_stock_request": ToolPlace(area="stock", place=90)}
    assert [s.name for s in collected["services"]] == [s.name for s in stock._BASE_SERVICES] + [
        "resolve_barcode", *BIN_SERVICES, "count_sheet_model", "stock_outflow", "due_work", "item_barcodes", *KIT_SERVICES, "landed_costs_of_bill", *LOT_SERVICES, "move_note_model",
        "receipt_warehouse", "free_quantity", "open_reservations", *SERIAL_SERVICES]
    assert {s.name for s in stock.SERVICES} == KNOWN_SERVICES | {"count_sheet_model", "due_work", "free_quantity", "open_reservations",
                                                                "stock_outflow", "resolve_barcode", "item_barcodes",
                                                                "landed_costs_of_bill", "receipt_warehouse"
                                                                } | set(BIN_SERVICES) | set(LOT_SERVICES) | set(KIT_SERVICES) | set(SERIAL_SERVICES)
    assert [c.name for c in collected["contracts"]] == [c.name for c in stock._BASE_CONTRACTS] + list(
        BARCODES) + list(CATALOG) + list(COUNT_PLANS) + list(COUNT_SHEET_WRITE) + list(DEFAULT_BIN) + list(LANDED) + list(LANDED_REVERSAL) + list(MOVES) + list(RESERVATIONS) + list(requests) + list(STOCK_VIEWS) + list(TRACES) + list(WAREHOUSES)
    assert {c.name: c.effect for c in collected["contracts"]} == KNOWN_CONTRACTS | BARCODES | CATALOG | COUNT_PLANS | COUNT_SHEET_WRITE | DEFAULT_BIN | LANDED | LANDED_REVERSAL | MOVES | RESERVATIONS | requests | STOCK_VIEWS | TRACES | WAREHOUSES
    assert stock.MANIFEST.contracts == {c.name: c.effect for c in collected["contracts"]}
    assert [(s.name, s.effect) for s in stock.MANIFEST.services] == [
        (s.name, s.effect) for s in stock.SERVICES]
    assert [c.name for c in stock.PLUGIN.contracts] == [c.name for c in collected["contracts"]]
    assert stock.PLUGIN.services == stock.SERVICES
    assert stock.MANIFEST.areas == collected["areas"] == list(stock._BASE_AREAS) + [
        COUNT_PLAN_AREA, WAREHOUSE_AREA]
    assert stock.MANIFEST.tool_areas == collected["tool_areas"] == (
        stock._BASE_TOOL_AREAS | BARCODE_PLACES | CATALOG_PLACES | COUNT_PLAN_PLACES | COUNT_SHEET_WRITE_PLACES
        | DEFAULT_BIN_PLACES | LANDED_PLACES | LANDED_REVERSAL_PLACES | MOVE_PLACES | RESERVATION_PLACES | places | STOCK_VIEW_PLACES | TRACE_PLACES | WAREHOUSE_PLACES)
    assert stock.MANIFEST.series == collected["series"] == ["SC", "GR", "OS", "SW", "CP", "RSV", "LC", "LOT", "MV",
                                                            "REQ"]
    assert stock.MANIFEST.voucher_types == collected["voucher_types"] == [
        *stock._BASE_VOUCHER_TYPES, "stock_landed_cost", "stock_landed_cost_moved", "stock_move"]
    assert stock.MANIFEST.posting_types == collected["posting_types"]
    assert set(stock.MANIFEST.posting_types) == set(stock._BASE_POSTING_TYPES) | {"stock_landed_cost", "stock_landed_cost_moved",
                                                                                      "stock_move"}
    for _key, _value in stock._BASE_POSTING_TYPES.items():
        assert stock.MANIFEST.posting_types[_key] == _value
    assert stock.MANIFEST.rights == collected["rights"] == stock._BASE_RIGHTS | LANDED_REVERSAL_RIGHTS
    assert stock.MANIFEST.uses == collected["uses"] == ["warehouse.package_by_barcode?",
                                                              "purchases.bill_expense_lines?", "manufacturing.voucher_numbers?",
                                                              "maintenance.voucher_numbers?", "sales.order_states?",
                                                              "sales.open_order_lines?", "sales.voucher_numbers?",
                                                              "purchases.voucher_numbers?"]
    assert stock.MANIFEST.approval_amounts == collected["approval_amounts"] == [
        *stock._BASE_APPROVAL_AMOUNTS, "record_count_sheet", "add_landed_cost", "reverse_landed_cost", "move_stock"]
    assert stock._BASE_APPROVAL_AMOUNTS == ["record_goods_received", "reverse_goods_received", "record_opening_stock",
                                            "record_stock_count", "write_off_stock", "cancel_stock_movement"]
    assert stock.MANIFEST.documents == collected["documents"] == [COUNT_SHEET] + MOVE_DOCUMENTS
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
    assert {s.name for s in collected["services"]} == (KNOWN_SERVICES | {"planted_service"}) - {
        "move_note_model"}
    assert collected["areas"][-1].key == "planted_area"
    assert collected["tool_areas"]["planted_contract"] == ToolPlace(area="planted_area", place=10)
    assert collected["series"][-1] == "PL"
    assert collected["voucher_types"][-1] == "planted_voucher"
    assert collected["uses"][-1] == "core.planted_use"
    assert [d.kind for d in collected["documents"]] == ["planted_kind"]
    assert collected["declares"]["due_work"] == ["planted_due_work"]
    assert collected["declares"]["series"] == ["PL"]
    plain = stock._collect()
    assert {c.name for c in plain["contracts"]} == set(KNOWN_CONTRACTS) | set(BARCODES) | set(CATALOG) | set(
        COUNT_PLANS) | set(COUNT_SHEET_WRITE) | set(DEFAULT_BIN) | set(LANDED) | set(LANDED_REVERSAL) | set(MOVES) | set(RESERVATIONS) | {"request_stock", "get_stock_request"} | set(STOCK_VIEWS) | set(TRACES) | set(
        WAREHOUSES)
    assert {s.name for s in plain["services"]} == KNOWN_SERVICES | {"count_sheet_model", "due_work",
                                                                   "free_quantity", "open_reservations", "stock_outflow", "resolve_barcode", "item_barcodes",
                                                                   "landed_costs_of_bill", "receipt_warehouse"} | set(
        BIN_SERVICES) | set(LOT_SERVICES) | set(KIT_SERVICES) | set(SERIAL_SERVICES)
    assert "planted_contract" not in plain["tool_areas"]
    assert "PL" not in plain["series"] and "planted_voucher" not in plain["voucher_types"]
    assert plain["documents"] == [COUNT_SHEET] + MOVE_DOCUMENTS
    assert [entry.service for entry in plain["declares"]["due_work"]] == ["due_work"]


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

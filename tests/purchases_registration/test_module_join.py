"""Registration by module: each module that defines DECLARES joins its contracts, services, reports and
declarations.

Today's contracts, services and declarations join unchanged. A planted module's contract, service, report and
declarations join the collected data, and removing the module removes it. A name given twice is an import error.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import erpclaw_purchases as purchases
from erpclaw_core.declarations import AreaDecl, DocumentDecl, DueWork, OwedSource, PostingType, ToolPlace
from erpclaw_core.module_registry import Joined, join_modules
from erpclaw_purchases import bills, cancel, declarations, make_bill, numbers


def _found():
    return join_modules("erpclaw_purchases", parts=("CONTRACTS", "SERVICES", "REPORTS"),
                        registered=purchases._REGISTERED)


def test_only_the_declarations_module_declares():
    assert declarations.DECLARES == {
        "areas": [AreaDecl(key="purchase_orders",
                           words="Purchase orders, receipts, returns and what suppliers still owe.", place=65)],
        "series": ["PO", "PRN", "RTN", "PCN"],
        "voucher_types": ["purchase_receipt", "purchase_return", "supplier_credit"],
        "owed_sources": [OwedSource("supplier_credit", "payable", item=False)],
        "attachment_types": ["purchase_order", "purchase_receipt", "supplier_bill", "supplier_credit"],
    }


def test_today_contracts_services_and_reports_join_unchanged():
    found = _found()
    registered = {sv.name for sv in make_bill.SERVICES}
    assert registered <= {s.name for s in purchases._BASE_SERVICES}
    assert registered.isdisjoint(s.name for s in found.services)
    collected = purchases._collect()
    assert collected["contracts"][:len(purchases._BASE_CONTRACTS)] == purchases._BASE_CONTRACTS
    assert collected["services"][:len(purchases._BASE_SERVICES)] == purchases._BASE_SERVICES
    assert collected["reports"][:len(purchases._BASE_REPORTS)] == purchases._BASE_REPORTS


def test_the_declarations_join_the_manifest_data():
    collected = purchases._collect()
    assert collected["series"] == ["BILL", "PO", "PRN", "RTN", "PCN"]
    assert collected["voucher_types"] == ["supplier_bill", "purchase_receipt", "purchase_return",
                                          "supplier_credit", "purchase_line_settlement"]
    assert [a.key for a in collected["areas"]] == ["purchases", "purchase_orders", "reorder"]
    assert collected["owed_sources"] == [*purchases._BASE_OWED_SOURCES,
                                         OwedSource("supplier_credit", "payable", item=False)]
    assert collected["attachment_types"] == ["purchase_order", "purchase_receipt", "supplier_bill",
                                             "supplier_credit"]


def test_manifest_and_plugin_follow_the_collected_data():
    collected = purchases._collect()
    assert purchases.MANIFEST.contracts == {c.name: c.effect for c in collected["contracts"]}
    assert [(s.name, s.effect) for s in purchases.MANIFEST.services] == [
        (s.name, s.effect) for s in purchases.SERVICES]
    assert purchases.SERVICES == collected["services"]
    assert [c.name for c in purchases.PLUGIN.contracts] == [c.name for c in collected["contracts"]]
    assert [r.name for r in purchases.PLUGIN.reports] == [r.name for r in collected["reports"]]
    assert purchases.MANIFEST.reports == [r.name for r in collected["reports"]]
    assert purchases.MANIFEST.areas == collected["areas"]
    assert purchases.MANIFEST.tool_areas == collected["tool_areas"]
    assert purchases.MANIFEST.series == collected["series"]
    assert purchases.MANIFEST.voucher_types == collected["voucher_types"]
    assert purchases.MANIFEST.posting_types == collected["posting_types"]
    assert purchases.MANIFEST.rights == collected["rights"]
    assert purchases.MANIFEST.uses == collected["uses"]
    assert purchases.MANIFEST.approval_amounts == collected["approval_amounts"]
    assert purchases.MANIFEST.documents == collected["documents"]
    assert purchases.MANIFEST.due_work == collected["due_work"]
    assert purchases.MANIFEST.owed_sources == collected["owed_sources"]
    assert purchases.MANIFEST.attachment_types == collected["attachment_types"]
    assert purchases.MANIFEST.version == "0.0.1"
    assert purchases.MANIFEST.owned_tables == [table.name for table in purchases.t.TABLES]


CONTRACT = SimpleNamespace(name="planted_contract", effect="read")
SERVICE = SimpleNamespace(name="planted_service", effect="write")
REPORT = SimpleNamespace(name="planted_report")
DECLARES = {
    "areas": [AreaDecl(key="planted_area", words="planted words", place=10)],
    "tool_areas": {"planted_contract": ToolPlace(area="planted_area", place=10)},
    "series": ["PL"],
    "voucher_types": ["planted_voucher"],
    "posting_types": {"planted_voucher": PostingType(moves="movable")},
    "rights": {"planted_contract": "reverse"},
    "uses": ["core.planted_use"],
    "approval_amounts": ["planted_approval"],
    "documents": [DocumentDecl(kind="planted_kind", series="PL", model="planted_service")],
    "due_work": [DueWork(service="planted_due", batches=[])],
    "owed_sources": [OwedSource("planted_voucher", "payable")],
    "attachment_types": ["planted_doc"],
}


def gathered(contracts=(CONTRACT,), services=(SERVICE,), reports=(REPORT,), declares=DECLARES):
    """One module's join, as the registry hands it over: its contracts, services, reports and declarations."""
    return Joined(contracts=list(contracts), services=list(services), declares=dict(declares),
                  parts={"REPORTS": list(reports)})


def test_planted_module_joins_and_removal_removes_it():
    collected = purchases._collect(gathered())
    assert collected["contracts"][-1].name == "planted_contract"
    assert collected["services"][-1].name == "planted_service"
    assert collected["reports"][-1].name == "planted_report"
    got = {c.name: c.effect for c in collected["contracts"]}
    assert got["planted_contract"] == "read"
    for contract in purchases._BASE_CONTRACTS:
        assert got[contract.name] == contract.effect
    names = {s.name for s in collected["services"]}
    assert {"planted_service"} | {s.name for s in purchases._BASE_SERVICES} <= names
    assert collected["areas"][-1].key == "planted_area"
    assert collected["tool_areas"]["planted_contract"] == ToolPlace(area="planted_area", place=10)
    assert collected["series"][-1] == "PL"
    assert collected["voucher_types"][-1] == "planted_voucher"
    assert collected["posting_types"]["planted_voucher"] == PostingType(moves="movable")
    assert collected["rights"]["planted_contract"] == "reverse"
    assert collected["uses"][-1] == "core.planted_use"
    assert collected["approval_amounts"][-1] == "planted_approval"
    assert [d.kind for d in collected["documents"]] == ["planted_kind"]
    assert collected["due_work"][-1].service == "planted_due"
    assert [(o.voucher_type, o.side) for o in collected["owed_sources"]][-1] == ("planted_voucher", "payable")
    assert collected["attachment_types"][-1] == "planted_doc"
    assert collected["declares"]["series"] == ["PL"]
    plain = purchases._collect()
    assert "planted_contract" not in {c.name for c in plain["contracts"]}
    assert "planted_service" not in {s.name for s in plain["services"]}
    assert "planted_report" not in {r.name for r in plain["reports"]}
    assert "planted_area" not in {a.key for a in plain["areas"]}
    assert "planted_contract" not in plain["tool_areas"]
    assert "PL" not in plain["series"] and "planted_voucher" not in plain["voucher_types"]
    assert "planted_voucher" not in plain["posting_types"]
    assert "planted_contract" not in plain["rights"]
    assert "core.planted_use" not in plain["uses"]
    assert "planted_approval" not in plain["approval_amounts"]
    assert "planted_kind" not in {d.kind for d in plain["documents"]}
    assert "planted_due" not in {k.service for k in plain["due_work"]}
    assert ("planted_voucher", "payable") not in {(o.voucher_type, o.side) for o in plain["owed_sources"]}
    assert "planted_doc" not in plain["attachment_types"]


def clash(contracts=(CONTRACT,), services=(SERVICE,), reports=(REPORT,), declares=DECLARES) -> None:
    with pytest.raises(ImportError):
        purchases._collect(gathered(contracts, services, reports, declares))


def test_a_contract_name_given_twice_is_an_import_error():
    clash(contracts=[bills.CONTRACT])


def test_a_service_name_given_twice_is_an_import_error():
    clash(services=[numbers.SERVICE])


def test_a_report_name_given_twice_is_an_import_error():
    clash(reports=[REPORT, REPORT])


def test_an_area_key_given_twice_is_an_import_error():
    clash(declares={**DECLARES, "areas": [AreaDecl(key="purchases", words="other words", place=5)]})


def test_a_tool_placed_twice_is_an_import_error():
    clash(declares={**DECLARES,
                    "tool_areas": {bills.CONTRACT.name: ToolPlace(area="planted_area", place=10)}})


def test_a_series_given_twice_is_an_import_error():
    clash(declares={**DECLARES, "series": ["BILL"]})


def test_a_voucher_type_given_twice_is_an_import_error():
    clash(declares={**DECLARES, "voucher_types": ["supplier_bill"]})


def test_a_posting_type_given_twice_is_an_import_error():
    clash(declares={**DECLARES, "posting_types": {"supplier_bill": PostingType(moves="movable")}})


def test_a_right_given_twice_is_an_import_error():
    clash(declares={**DECLARES, "rights": {cancel.CANCEL_CONTRACT.name: "reverse"}})


def test_a_use_given_twice_is_an_import_error():
    clash(declares={**DECLARES, "uses": ["core.planted_use", "core.planted_use"]})


def test_an_approval_amount_given_twice_is_an_import_error():
    clash(declares={**DECLARES, "approval_amounts": ["planted_approval", "planted_approval"]})


def test_a_document_kind_given_twice_is_an_import_error():
    clash(declares={**DECLARES, "documents": [
        DocumentDecl(kind="planted_kind", series="PL", model="planted_service"),
        DocumentDecl(kind="planted_kind", series="PL", model="planted_service")]})


def test_a_due_work_service_given_twice_is_an_import_error():
    clash(declares={**DECLARES, "due_work": [DueWork(service="planted_due", batches=[]),
                                             DueWork(service="planted_due", batches=[])]})


def test_an_owed_source_given_twice_is_an_import_error():
    clash(declares={**DECLARES, "owed_sources": [OwedSource("supplier_bill", "payable")]})


def test_an_attachment_type_given_twice_is_an_import_error():
    clash(declares={**DECLARES, "attachment_types": ["planted_doc", "planted_doc"]})

"""The loader's refusals for the manifest declarations, each with a planted plugin: a second owner of a series,
an area, an account role, a document kind, a report and an export file; a declaration that names what is not the
plugin's own; a newer plugin contract; a default connector. A well-formed planted plugin loads."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

import service_plugins as sp  # tests/ is on the path (pytest rootdir)
from erpclaw_core import plugins
from erpclaw_core.declarations import (AreaDecl, DocumentDecl, ExportFile, PostingType, Report, RoleDecl,
                                       ToolPlace)
from erpclaw_core.manifest import ServiceDecl
from erpclaw_core.plugins import Plugin, PluginRefused, Registry
from test_plugins import fill, refused

OTHER = "extra_other"


@pytest.fixture(autouse=True)
def _loaded_registry():
    plugins.load_plugins()


def _planted(name: str, *, contracts=(), services=(), report_names=(), export_files=(),
             kind: str = "business-module", declare: dict | None = None, **over) -> Plugin:
    cons, svcs = list(contracts), list(services)
    over.setdefault("contracts", {c.name: c.effect for c in cons})
    over.setdefault("services", [ServiceDecl(name=s.name, effect=s.effect) for s in svcs])
    over.setdefault("reports", list(report_names))
    over.setdefault("export_files", list(export_files))
    over.update(declare or {})
    return Plugin(manifest=sp.manifest(name, **over), kind=kind, contracts=cons, services=svcs,
                  reports=[Report(n, n, lambda *a: None) for n in report_names],
                  exports=[ExportFile("area", f, 10, lambda *a: None) for f in export_files],
                  artifact_digest="0" * 64)


def _consumer(**over) -> Plugin:
    return _planted(sp.CONSUMER, contracts=list(sp.CONSUMER_CONTRACTS),
                    services=list(sp.PROVIDER_SERVICES), **over)


def test_a_second_owner_of_a_series_is_refused():
    assert "series INV is already declared by sales" in refused(_consumer(series=["INV"]))


def test_a_second_owner_of_an_area_is_refused():
    area = [AreaDecl(key="invoices", words="other words", place=5)]
    assert "area invoices is already declared by sales" in refused(_consumer(areas=area))


def test_a_second_owner_of_an_account_role_is_refused():
    assert "account role stock is already declared by core" in refused(
        _consumer(account_roles=[RoleDecl(name="stock")]))


def test_a_second_owner_of_a_document_kind_is_refused():
    doc = [DocumentDecl(kind="planted_invoice", series="INV", model="quote")]
    first = _planted("extra_first", services=list(sp.PROVIDER_SERVICES), documents=doc)
    second = _planted(OTHER, services=list(sp.PROVIDER_SERVICES), documents=doc)
    assert "document kind planted_invoice is already declared by extra_first" in refused(first, second)


def test_a_second_owner_of_a_report_is_refused():
    assert "report dup is already declared by extra_first" in refused(
        _planted("extra_first", report_names=["dup"]), _planted(OTHER, report_names=["dup"]))


def test_a_second_owner_of_an_export_file_is_refused():
    assert "export file dup.csv is already declared by extra_first" in refused(
        _planted("extra_first", export_files=["dup.csv"]), _planted(OTHER, export_files=["dup.csv"]))


def test_reports_and_export_files_match_their_objects():
    assert "its reports differ from its manifest" in refused(
        _planted("extra_first", report_names=["kept"], declare={"reports": ["other"]}))
    assert "its export files differ from its manifest" in refused(
        _planted("extra_first", export_files=["kept.csv"], declare={"export_files": ["other.csv"]}))


def test_an_area_key_with_a_hyphen_is_refused():
    with pytest.raises(ValidationError):
        AreaDecl(key="bank-feeds", words="bank feeds", place=10)


def test_a_tool_place_of_what_is_not_the_plugins_own_contract_is_refused():
    place = {"create_invoice": ToolPlace(area="invoices", place=5)}
    assert "places contract create_invoice, which is not one of its contracts" in refused(
        _consumer(tool_areas=place))


def test_a_posting_type_of_what_is_not_the_plugins_own_voucher_type_is_refused():
    posting = {"sales_invoice": PostingType(moves="movable")}
    assert "posting type sales_invoice is not one of its voucher types" in refused(
        _consumer(posting_types=posting))
    posting = {"planted_sale": PostingType(moves="movable", undo_action="create_invoice")}
    assert "undo action create_invoice is not one of its contracts" in refused(
        _consumer(voucher_types=["planted_sale"], posting_types=posting))


def test_a_right_for_what_is_not_the_plugins_own_contract_or_permission_is_refused():
    assert "declares a right for create_invoice, which is not one of its contracts" in refused(
        _consumer(rights={"create_invoice": "reverse"}))
    assert "declares right fly for svc_post, which is not a permission" in refused(
        _consumer(rights={"svc_post": "fly"}))


def test_a_setup_action_that_is_not_one_of_its_write_contracts_is_refused():
    assert "setup action svc_read is not one of its write contracts" in refused(
        _consumer(setup_action="svc_read"))
    assert "setup action cancel_invoice is not one of its write contracts" in refused(
        _consumer(setup_action="cancel_invoice"))


def test_an_open_work_read_that_is_not_one_of_its_read_services_is_refused():
    assert "open work record is not one of its read services" in refused(_consumer(open_work="record"))
    assert "open work quote2 is not one of its read services" in refused(_consumer(open_work="quote2"))


def test_a_document_on_an_undeclared_series_or_foreign_model_is_refused():
    doc = [DocumentDecl(kind="planted_invoice", series="ZZZ", model="quote")]
    assert "series ZZZ, which no loaded plugin declares" in refused(
        _planted("extra_first", services=list(sp.PROVIDER_SERVICES), documents=doc))
    doc = [DocumentDecl(kind="planted_invoice", series="INV", model="record")]
    assert "reads record, which is not one of its read services" in refused(
        _planted("extra_first", services=list(sp.PROVIDER_SERVICES), documents=doc))


def test_a_plugin_that_needs_a_newer_contract_is_refused_with_the_fix():
    with pytest.raises(PluginRefused) as caught:
        fill(_consumer(plugin_contract="plugin/6"))
    assert str(caught.value) == ("plugin svc_consumer: needs plugin contract plugin/6, this engine offers "
                                 "plugin/5. Install a newer engine.")


def test_a_default_connector_is_refused():
    assert 'declares tier "default", but it is a connector' in refused(
        _consumer(kind="connector", tier="default"))


def test_shapeless_declarations_are_refused():
    with pytest.raises(ValidationError):
        sp.manifest("extra_first", series=["lower"])
    with pytest.raises(ValidationError):
        sp.manifest("extra_first", series=["TOOLONG"])
    with pytest.raises(ValidationError):
        sp.manifest("extra_first", plugin_contract="contract 2")
    with pytest.raises(ValidationError):
        PostingType(moves="protected")
    with pytest.raises(ValidationError):
        RoleDecl(name="half", root="asset")


def test_a_planted_plugin_with_every_declaration_loads():
    planted = _consumer(
        plugin_contract="plugin/5", tier="default", setup_action="svc_post", open_work="quote",
        areas=[AreaDecl(key="planted_area", words="the planted area", place=5)],
        tool_areas={"svc_read": ToolPlace(area="planted_area", place=10)},
        series=["ZZ"], posting_types={"planted_sale": PostingType(moves="movable")},
        voucher_types=["planted_sale"], rights={"svc_post": "reverse"},
        account_roles=[RoleDecl(name="planted_role")],
        documents=[DocumentDecl(kind="planted_invoice", series="ZZ", model="quote")],
        report_names=["planted_report"], export_files=["planted.csv"])
    r = fill(planted)
    assert isinstance(r, Registry)
    assert r.reports["planted_report"].title == "planted_report"
    assert r.report_plugin["planted_report"] == sp.CONSUMER
    assert r.exports["planted.csv"].place == 10
    assert r.export_plugin["planted.csv"] == sp.CONSUMER

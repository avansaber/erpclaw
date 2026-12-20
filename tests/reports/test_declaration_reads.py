"""Reports, transaction corrections and exports follow the loaded declarations."""
from __future__ import annotations

import ast
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock, call
from zipfile import ZipFile

import pytest

from erpclaw_core import contracts, db, door, journal_export, ledger, plugins, voucher_numbers
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.contracts import Result
from erpclaw_core.declarations import ExportFile, Report
from erpclaw_plugin_kit import check_imports
from erpclaw_plugin_kit.target import Target
from erpclaw_reports import GetReport, run_report
from erpclaw_transactions import numbers
from erpclaw_year_end import close

from service_plugins import install, manifest, register


def _properties(books, owner, action):
    tool = next(t["function"] for t in door.tools(books, owner) if t["function"]["name"] == action)
    return tool["parameters"]["properties"]


def _watch(monkeypatch, module, name):
    spy = Mock(wraps=getattr(module, name))
    monkeypatch.setattr(module, name, spy)
    return spy


def _last_month_costs(ctx, inp):
    return Result("One cost row.", {"rows": [{"account": "6100", "value": "12.30"}]})


def test_get_report_lists_declared_reports_only(engine, monkeypatch):
    """1. The schema, builder and refusals follow the declared reports and their owners."""
    owner = door.person(engine)

    def run(**fields):
        return door.act(engine, "get_report", fields, owner)

    def schema():
        return _properties(engine, owner, "get_report")["report"]

    original = schema()
    missing = "ERPClaw has no report called missing. The reports are: "
    end = ". Nothing was changed."
    original_unknown = run(report="missing")
    assert original_unknown["code"] == "report_unknown"
    enabled_names = original_unknown["text"].removeprefix(missing).removesuffix(end).split(", ")
    assert enabled_names == sorted(enabled_names)

    app = "extra_reports"
    name = "costs_last_month"
    planted = plugins.Plugin(manifest=manifest(app, reports=[name]), kind="business-module",
                             artifact_digest="0" * 64,
                             reports=[Report(name, "Last month's costs", _last_month_costs)])
    install(monkeypatch, engine, planted)
    monkeypatch.setattr(planted, "reports", [
        *planted.reports, Report(name, "Duplicate title", lambda ctx, inp: Result("Duplicate builder."))])
    order = _watch(monkeypatch, plugins, "loaded_order")
    declarations = _watch(monkeypatch, plugins, "reports_of")
    enabled = _watch(monkeypatch, plugins, "is_enabled")

    titles = original["description"].removeprefix("Which report: ").removesuffix(".").split("; ")
    expected = {**original, "enum": sorted([*original["enum"], name]),
                "description": "Which report: " + "; ".join(sorted([
                    *titles, "costs_last_month = Last month's costs"])) + "."}
    assert schema() == expected
    schema_reads = order.call_count, declarations.call_args_list.copy()
    order.reset_mock()
    declarations.reset_mock()

    read = run(report=name)
    assert (read["kind"], read["text"], read["data"]) == (
        "read", "One cost row.", {"rows": [{"account": "6100", "value": "12.30"}]})
    prior_checks = enabled.call_count
    unknown = run(report="missing")
    unknown_owners = [seen.args[1] for seen in enabled.call_args_list[prior_checks:]]
    assert (unknown["code"], unknown["text"]) == (
        "report_unknown", missing + ", ".join(sorted([*enabled_names, name])) + end)
    cash = run(report=name, basis="cash")
    assert (cash["code"], cash["field"], cash["text"]) == (
        "cash_basis_not_offered", "basis",
        "costs_last_month is on the accrual basis only; the cash basis is for profit_and_loss. Nothing was changed.")

    card = door.act(engine, "switch_off_plugin", {"plugin": app}, owner)
    assert card["kind"] == "card", card
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    disabled = run(report=name)
    assert disabled == {
        "kind": "switch_on", "action": "get_report", "plugin": app, "title": "Extra_reports",
        "text": "Extra_reports is not switched on in these books. A card can switch it on.",
        "next_action": "switch_on_plugin", "next_fields": {"plugin": app},
    }
    with engine.connect() as conn, pytest.raises(Refusal) as caught:
        run_report(company_ctx(conn), GetReport(report=name))
    assert (caught.value.code, caught.value.data, caught.value.message) == (
        "plugin_not_enabled", {"plugin": app}, "The extra_reports app is not enabled in these books.")
    assert run(report="missing") == original_unknown
    tool_reads = order.call_count, declarations.call_args_list.copy()
    assert schema() == expected

    assert schema_reads[0] and schema_reads[1].count(call(app)) == 1, (
        "The schema must read the public report declarations once per loaded app.")
    assert tool_reads[0] and call(app) in tool_reads[1], "get_report must read the public report declarations."
    assert [seen.args[1] for seen in enabled.call_args_list].count(app) == 6
    assert app in unknown_owners and len(unknown_owners) == len(set(unknown_owners))


def test_recategorize_refuses_a_protected_type_with_its_undo_words(engine, monkeypatch):
    """2. The document's owner, posting declaration and title come from the public reads."""
    owner = door.person(engine)
    planted = plugins.Plugin(manifest=manifest("expenses_archive", voucher_types=["old_expense"]),
                             kind="business-module", title="Expenses Archive", artifact_digest="0" * 64)
    register(monkeypatch, planted)
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        rent, bank = (ledger.account_by_number(ctx, n)["id"] for n in ("6100", "1100"))
        lines = [ledger.Line(rent, debit=Decimal("12.30")), ledger.Line(bank, credit=Decimal("12.30"))]
        # These older posting types have no action that creates them now.
        ledger.post(ctx, date(2026, 9, 3), "old_expense", "EXP-OLD", lines)
        ledger.post(ctx, date(2026, 9, 3), "old_import", "IMPORT-OLD", lines)

    declarations = _watch(monkeypatch, plugins, "owner_of_voucher_type")
    titles = _watch(monkeypatch, plugins, "title_of")

    def refused(voucher, line, text):
        out = door.act(engine, "recategorize_transaction", {
            "voucher": voucher, "line": line, "account": "6300"}, owner)
        assert (out["kind"], out["code"], out["text"]) == ("refusal", "document_has_undo", text)

    refused("INV-2026-00001", 2,
            "INV-2026-00001 is an invoice; to fix it, cancel the invoice and record it again.")
    refused("EXP-OLD", 1,
            "EXP-OLD is a document of Expenses Archive; to fix it, undo that document and record it again.")
    monkeypatch.setattr(planted, "title", "")
    refused("EXP-OLD", 1,
            "EXP-OLD is a document of expenses_archive; to fix it, undo that document and record it again.")
    refused("IMPORT-OLD", 1,
            "IMPORT-OLD is a document; to fix it, undo that document and record it again.")

    assert declarations.call_args_list == [
        call("sales_invoice"), call("old_expense"), call("old_expense"), call("old_import")]
    assert titles.call_args_list == [call("expenses_archive"), call("expenses_archive")]


def _grants(ctx, lo, hi):
    return ("name",), [{"name": "Harbour grant"}]


def test_export_areas_match_the_declared_files(base_books, monkeypatch):
    """3. Area choices, file order, builders and journal bytes follow the public reads."""
    books = base_books
    owner = door.person(books)
    app = "extra_exports"
    planted = plugins.Plugin(
        manifest=manifest(app, export_files=["z_grants.csv", "a_grants.csv", "scholarships.csv"]),
        kind="business-module", artifact_digest="0" * 64,
        exports=[ExportFile("grants", "z_grants.csv", 20, _grants),
                 ExportFile("grants", "a_grants.csv", 20, _grants),
                 ExportFile("scholarships", "scholarships.csv", 20, _grants)])
    register(monkeypatch, planted)
    monkeypatch.setattr(plugins.REGISTRY, "order", [*plugins.REGISTRY.order, app])
    order = _watch(monkeypatch, plugins, "loaded_order")
    declarations = _watch(monkeypatch, plugins, "exports_of")
    query = _watch(monkeypatch, journal_export, "journal_query")
    cell = _watch(monkeypatch, journal_export, "cell")
    areas = _properties(books, owner, "export_books")["areas"]["items"]["enum"]
    assert areas == ["accounts", "grants", "journal", "scholarships", "customers", "suppliers",
                     "items", "invoices", "payments", "bills", "stock"]
    schema_reads = order.call_count, declarations.call_args_list.copy()
    order.reset_mock()
    declarations.reset_mock()

    posted_numbers = []
    for day, amount in (("2026-10-02", "12.30"), ("2026-10-01", "45.60")):
        card = door.act(books, "record_journal", {
            "date": day, "memo": "=Rent, October",
            "lines": [{"account": "6100", "debit": amount}, {"account": "1100", "credit": amount}],
        }, owner)
        assert card["kind"] == "card", card
        posted = door.approve(books, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        posted_numbers.append(posted["data"]["number"])

    read = door.act(books, "export_books", {"areas": ["scholarships", "journal", "grants"]}, owner)
    assert read["kind"] == "read", read
    first, second = posted_numbers
    with ZipFile(db.data_root() / "exports" / read["data"]["path"]) as archive:
        assert archive.namelist() == ["a_grants.csv", "z_grants.csv", "journal.csv", "scholarships.csv"]
        for name in ("a_grants.csv", "z_grants.csv", "scholarships.csv"):
            assert archive.read(name) == b"name\nHarbour grant\n"
        assert archive.read("journal.csv") == (
            "posting_date,seq,voucher_type,voucher_id,memo,line_no,account_number,account_name,party,debit,credit,"
            "currency,rate,functional_currency,functional_debit,functional_credit,kind\n"
            f'2026-10-02,1,journal,{first},"\'=Rent, October",1,6100,Rent,,12.30,0.00,USD,1,USD,12.30,0.00,measured\n'
            f'2026-10-02,1,journal,{first},"\'=Rent, October",2,1100,Bank,,0.00,12.30,USD,1,USD,0.00,12.30,measured\n'
            f'2026-10-01,2,journal,{second},"\'=Rent, October",1,6100,Rent,,45.60,0.00,USD,1,USD,45.60,0.00,measured\n'
            f'2026-10-01,2,journal,{second},"\'=Rent, October",2,1100,Bank,,0.00,45.60,USD,1,USD,0.00,45.60,measured\n'
        ).encode()

    assert schema_reads[0] and call(app) in schema_reads[1], "Export choices must read the public declarations."
    assert order.called and call(app) in declarations.call_args_list, "Export files must use the public declarations."
    assert query.call_count == 1
    assert call("memo", "=Rent, October") in cell.call_args_list
    assert call("debit", "12.30") in cell.call_args_list


def test_four_apps_stay_within_the_published_contract():
    """Scan imports, core attributes and metadata table reads, and check the shared token and models."""
    plugins.load_plugins()
    root = Path(__file__).resolve().parents[2]
    findings = []
    for app in ("reports", "transactions", "export", "year-end"):
        package = root / "plugins" / f"erpclaw-{app}" / "src" / f"erpclaw_{app.replace('-', '_')}"
        target = Target(plugin=plugins.REGISTRY.plugins[app.replace("-", "_")], package=package)
        findings.extend(f"{app}/{finding}" for finding in check_imports.run(target, None))

    tree = ast.parse(Path(close.__file__).read_text(encoding="utf-8"))
    preview = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "preview_close")
    if (getattr(close, "state_token", None) is not contracts.state_token
            or not any(isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                       and node.func.id == "state_token" for node in ast.walk(preview))):
        findings.append("year-end/close.py: preview_close must call the shared state_token")
    actual = (numbers.SERVICE.input_model, numbers.SERVICE.output_model)
    expected = (voucher_numbers.VoucherNumbersIn, voucher_numbers.VoucherNumbersOut)
    model_names = ("VoucherPair", "VoucherNumbersIn", "VoucherNumber", "VoucherPosting", "VoucherNumbersOut")
    if actual != expected or any(getattr(numbers, name, None) is not getattr(voucher_numbers, name)
                                 for name in model_names):
        findings.append("transactions/numbers.py: voucher_numbers must use the shared service models")

    assert not findings, "\n" + "\n".join(findings)

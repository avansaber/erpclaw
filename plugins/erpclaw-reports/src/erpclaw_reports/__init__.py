"""Reports plugin: one read action over named builders."""
from __future__ import annotations

import datetime as dt
import importlib
import pkgutil
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field

from erpclaw_core import plugins
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Contract, Input, Result
from erpclaw_core.core_contracts import MetricPeriod
from erpclaw_core.declarations import Report
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from . import builders
from . import shared
from .sums_service import SERVICES


def _lower_root(v):
    if isinstance(v, str):
        return v.lower()
    return v


RootType = Annotated[Literal["asset", "liability", "equity", "income", "expense"],
                     BeforeValidator(_lower_root)]


class GetReport(Input):
    report: str = Field(description="Which report. One of the listed names.")
    period: MetricPeriod | None = Field(default=None, description=(
        "Which dates the report covers: kind this_month, last_month, year (with year) or from_to "
        "(with start and end). Leave empty for as of today (a balance) or the current financial year to today."))
    as_of: dt.date | None = Field(default=None, description=(
        "The date a balance is taken at, YYYY-MM-DD. Leave empty for today."))
    account: str | None = Field(default=None, description=(
        "An account number or name to limit the lines to."))
    party: str | None = Field(default=None, description=(
        "A customer or supplier name to limit the lines to."))
    customer: str | None = Field(default=None, description=(
        "A customer name the report is limited to."))
    supplier: str | None = Field(default=None, description=(
        "A supplier name the report is limited to."))
    project: str | None = Field(default=None, min_length=1, max_length=40, description=(
        "Project name or number for project_job_cost. Leave empty for all open projects."))
    order: str | None = Field(default=None, max_length=30, description=(
        "The purchase order a report is limited to."))
    requester: str | None = Field(default=None, max_length=120, description=(
        "The person who asked for the orders."))
    old_days: int | None = Field(default=None, ge=1, le=3650, description=(
        "Only orders older than this many days."))
    root_type: RootType | None = Field(default=None, description="Limit to one root.")
    page: int | None = Field(default=None, ge=1, description=(
        "Page number, 500 lines per page. Leave empty for page 1."))
    basis: Literal["accrual", "cash"] = Field(default="accrual", description=(
        "accrual (the default): income and costs on the dates of their documents. cash: income when customers "
        "pay and bill costs when bills are paid; only profit_and_loss takes it. Not a cash balance: for that use "
        "account_balances or balance_sheet. get_metric figures are always accrual."))


REPORTS: dict = {}
for _, _mod_name, _ in sorted(pkgutil.iter_modules(builders.__path__), key=lambda x: x[1]):
    _mod = importlib.import_module(f"{__package__}.builders.{_mod_name}")
    if hasattr(_mod, "REPORT_NAME"):
        REPORTS[_mod.REPORT_NAME] = _mod


# The one report that takes the cash basis; every other report refuses it by name.
CASH_REPORT = "profit_and_loss"

REPORT_LABELS = {
    "profit_and_loss": "Profit and loss: what the business made in a period (sales, costs and net profit)",
}


def _registry_reports() -> dict[str, tuple[str, Report]]:
    """Each declared report as (its owner, its Report), in loaded app order."""
    out = {}
    for name in plugins.loaded_order():
        for report in plugins.reports_of(name):
            out.setdefault(report.name, (name, report))
    return out


def _report_hook(schema: dict) -> dict:
    by_name = _registry_reports()
    names = sorted(by_name)
    schema["properties"]["report"]["enum"] = names
    schema["properties"]["report"]["description"] = "Which report: " + "; ".join(
        f"{n} = {REPORT_LABELS.get(n, by_name[n][1].title)}" for n in names) + "."
    return schema


def run_report(ctx: Ctx, inp: GetReport) -> Result:
    if inp.period is not None:
        shared.resolve_period(ctx, inp)
    reports = _registry_reports()
    found = reports.get(inp.report)
    if found is None:
        owners = dict.fromkeys(owner for owner, _ in reports.values())
        enabled = {owner for owner in owners if plugins.is_enabled(ctx.conn, owner)}
        names = sorted(name for name, (owner, _) in reports.items() if owner in enabled)
        raise Refusal(
            f"ERPClaw has no report called {inp.report}. The reports are: {', '.join(names)}. "
            "Nothing was changed.", "report_unknown")
    owner, report = found
    if not plugins.is_enabled(ctx.conn, owner):
        raise Refusal(f"The {owner} app is not enabled in these books.", "plugin_not_enabled",
                      plugin=owner)
    if inp.basis == "cash" and inp.report != CASH_REPORT:
        raise Refusal(f"{inp.report} is on the accrual basis only; the cash basis is for {CASH_REPORT}. "
                      "Nothing was changed.", "cash_basis_not_offered", field="basis")
    return report.build(ctx, inp)


GET_REPORT = Contract(
    "get_report", "reports", "read",
    "Run one named whole report over these books: profit and loss, balance sheet, cash flow, "
    "trial balance, ledger, aged lists, by customer or supplier. Returns the report with its rows. "
    "Reads only; answers at once. For a single figure of a period "
    "(sales, receivables, payables, profit as sales less the cost of goods sold), use get_metric. "
    "For income, costs and profit of a period, use profit_and_loss. "
    "A cash or bank balance is this tool (account_balances or balance_sheet); "
    "net profit is the profit_and_loss report.",
    GetReport, run=run_report, schema_hook=_report_hook,
    amounts=("total", "value", "row", "outstanding", "open_value", "ordered", "ordered_value", "received_value",
             "billed", "billed_value", "paid", "paid_value", "rest"),
)


MANIFEST = Manifest(
    name="reports", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-reports",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026",
    depends={},
    conflicts=[], owned_tables=[], contracts={"get_report": "read"}, calls=[],
    slots={}, voucher_types=[],
    capabilities=Capabilities(network=[], files=[]), metrics=[],
    uses=["sales.open_invoices?", "purchases.supplier_credits?", "purchases.bill_due_dates?",
          "*.voucher_numbers?",
          "sales.paid_on_invoices?", "stock.landed_costs_of_bill?", "payroll_import.cash_runs?"],
    plugin_contract="plugin/6", tier="default",
    reports=sorted(REPORTS),
    services=[ServiceDecl(name=service.name, effect=service.effect) for service in SERVICES],
)
PLUGIN = Plugin(
    manifest=MANIFEST, kind="business-module", contracts=[GET_REPORT], services=SERVICES,
    reports=[Report(name, REPORTS[name].TITLE, REPORTS[name].build) for name in sorted(REPORTS)],
    title="Reports", adds="Profit, balance sheet, cash flow and other reports over these books.", sends="",
)

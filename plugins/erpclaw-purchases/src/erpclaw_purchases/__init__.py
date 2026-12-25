"""Purchases plugin: supplier bills."""
from erpclaw_core.declarations import AreaDecl, ExportFile, OwedSource, PostingType, ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, Source
from erpclaw_core.module_registry import join_modules
from erpclaw_core.plugins import Plugin

from . import bills
from . import cancel
from . import export_files
from . import make_bill
from . import numbers
from . import queries
from . import submit
from . import suppliers
from . import tables as t


# ---------------------------------------------------------------- registration by module
# Each module of this package that defines DECLARES joins its CONTRACTS (each name and effect into the manifest's
# contracts, the objects into the plugin's), its SERVICES (into both service lists), its REPORTS (the objects into
# the plugin's, their names into the manifest's) and its declarations into the manifest and the plugin below.
# make_bill's services predate the scan and stay registered here; the scan leaves them out. Today's contracts,
# services and declarations stay as they are; a name given twice is an import error. New subjects arrive as new
# modules; this file does not change for them.

_BASE_CONTRACTS = [bills.CONTRACT, submit.CONTRACT, queries.CONTRACT,
                   cancel.CANCEL_CONTRACT, cancel.DELETE_CONTRACT,
                   suppliers.SET_BANK_CONTRACT, suppliers.GET_SUPPLIER_CONTRACT]
_BASE_SERVICES = [numbers.SERVICE, *make_bill.SERVICES]
_BASE_REPORTS: list = []
_BASE_USES = ["budgets.spend_left?", "budgets.check_spend?", "currency.lookup_rate?", "currency.convert?", "tax.compute?", "tax.store?",
              "tax.remove_unposted?", "tax.stored_lines?", "tax.stored_lines_batch?", "tax.rates_by_id?", "tax.choices_on?", "tax.purchase_taxes?",
              "fixed_assets.assets_of_bill?", "stock.receipt_of_voucher?", "stock.landed_costs_of_bill?", "transactions.move_journals?",
              "transactions.line_moves?"]
_BASE_AREAS = [AreaDecl(key="purchases", words="suppliers, their bills, expenses and payments to suppliers",
                        place=60)]
_BASE_TOOL_AREAS = {"record_bill": ToolPlace(area="purchases", place=10),
                    "submit_bill": ToolPlace(area="purchases", place=20),
                    "cancel_bill": ToolPlace(area="purchases", place=30),
                    "delete_draft_bill": ToolPlace(area="purchases", place=40),
                    "list_bills": ToolPlace(area="purchases", place=50),
                    "set_supplier_bank": ToolPlace(area="purchases", place=120),
                    "get_supplier": ToolPlace(area="purchases", place=130)}
_BASE_SERIES = ["BILL"]
_BASE_VOUCHER_TYPES = ["supplier_bill"]
_BASE_POSTING_TYPES = {"supplier_bill": PostingType(moves="movable")}
_BASE_RIGHTS = {"cancel_bill": "reverse"}
_BASE_DOCUMENTS: list = []
_BASE_DUE_WORK: list = []
_BASE_OWED_SOURCES = [OwedSource("supplier_bill", "payable", item=True),
                      OwedSource("supplier_bill:reversal", "payable")]
_BASE_ATTACHMENT_TYPES: list = []
_BASE_APPROVAL_AMOUNTS: list = [bills.NAME, submit.NAME, cancel.CANCEL_NAME]
# The scan's `registered`: make_bill's services, which this file registers itself.
_REGISTERED = frozenset(sv.name for sv in make_bill.SERVICES)


def _extend(key, base, declares):
    """The base list with the modules' entries; an entry given twice is an import error."""
    joined = list(base)
    for entry in declares.get(key, ()):
        if entry in joined:
            raise ImportError(f"{key} {entry} is declared a second time")
        joined.append(entry)
    return joined


def _merge(key, base, declares):
    """The base map with the modules' entries; a name given twice is an import error."""
    joined = dict(base)
    for name, value in declares.get(key, {}).items():
        if name in joined:
            raise ImportError(f"{key} {name} is declared a second time")
        joined[name] = value
    return joined


def _collect(gathered=None):
    """Today's contracts, services, reports and declarations, joined with each declaring module's own.

    The modules' CONTRACTS join the contracts, their SERVICES join both service lists, their REPORTS join the
    reports, and their DECLARES join key by key: areas, tool_areas, series, voucher_types, posting_types,
    rights, approval_amounts, uses, documents, due_work, owed_sources and attachment_types. The manifest takes
    the keys it offers; every other joined key stays readable in the returned declares.
    """
    joined = gathered if gathered is not None else join_modules(
        "erpclaw_purchases", parts=("CONTRACTS", "SERVICES", "REPORTS"), registered=_REGISTERED)
    contracts = list(_BASE_CONTRACTS)
    known = {c.name for c in contracts}
    for contract in joined.contracts:
        if contract.name in known:
            raise ImportError(f"contract {contract.name} is registered a second time")
        known.add(contract.name)
        contracts.append(contract)
    services = list(_BASE_SERVICES)
    offered = {s.name for s in services}
    for candidate in joined.services:
        if candidate.name in offered:
            raise ImportError(f"service {candidate.name} is registered a second time")
        offered.add(candidate.name)
        services.append(candidate)
    reports = list(_BASE_REPORTS)
    named = {r.name for r in reports}
    for report in joined.parts.get("REPORTS", ()):
        if report.name in named:
            raise ImportError(f"report {report.name} is registered a second time")
        named.add(report.name)
        reports.append(report)
    declares = joined.declares
    areas = list(_BASE_AREAS)
    placed = {a.key for a in areas}
    for area in declares.get("areas", ()):
        if area.key in placed:
            raise ImportError(f"area {area.key} is declared a second time")
        placed.add(area.key)
        areas.append(area)
    documents = list(_BASE_DOCUMENTS)
    kinds = {d.kind for d in documents}
    for document in declares.get("documents", ()):
        if document.kind in kinds:
            raise ImportError(f"document kind {document.kind} is declared a second time")
        kinds.add(document.kind)
        documents.append(document)
    owed_sources = list(_BASE_OWED_SOURCES)
    owned = {(o.voucher_type, o.side) for o in owed_sources}
    for source in declares.get("owed_sources", ()):
        if (source.voucher_type, source.side) in owned:
            raise ImportError(f"owed source {source.voucher_type} ({source.side}) is declared a second time")
        owned.add((source.voucher_type, source.side))
        owed_sources.append(source)
    due_work = list(_BASE_DUE_WORK)
    served = {k.service for k in due_work}
    for kind in declares.get("due_work", ()):
        if kind.service in served:
            raise ImportError(f"due work {kind.service} is declared a second time")
        served.add(kind.service)
        due_work.append(kind)
    return {"contracts": contracts, "services": services, "reports": reports, "areas": areas,
            "tool_areas": _merge("tool_areas", _BASE_TOOL_AREAS, declares),
            "series": _extend("series", _BASE_SERIES, declares),
            "voucher_types": _extend("voucher_types", _BASE_VOUCHER_TYPES, declares),
            "posting_types": _merge("posting_types", _BASE_POSTING_TYPES, declares),
            "rights": _merge("rights", _BASE_RIGHTS, declares),
            "uses": _extend("uses", _BASE_USES, declares),
            "approval_amounts": _extend("approval_amounts", _BASE_APPROVAL_AMOUNTS, declares),
            "documents": documents, "due_work": due_work, "owed_sources": owed_sources,
            "attachment_types": _extend("attachment_types", _BASE_ATTACHMENT_TYPES, declares),
            "declares": declares}


def _build(collected):
    """The manifest and the plugin from collected modules' data: the contracts and the services in both lists,
    the reports by name in the manifest and as objects in the plugin, and the joined declarations."""
    services = collected["services"]
    manifest = Manifest(
        name="purchases", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-purchases",
        licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
        engine=">=0.0.2", after_core_revision="0026", depends={}, conflicts=[],
        owned_tables=[tbl.name for tbl in t.TABLES],
        contracts={c.name: c.effect for c in collected["contracts"]}, calls=[],
        slots={}, voucher_types=collected["voucher_types"],
        capabilities=Capabilities(network=[], files=[]), metrics=[],
        uses=collected["uses"],
        services=[ServiceDecl(name=sv.name, effect=sv.effect) for sv in services],
        plugin_contract="plugin/6", tier="default", series=collected["series"],
        areas=collected["areas"], tool_areas=collected["tool_areas"],
        posting_types=collected["posting_types"], rights=collected["rights"],
        documents=collected["documents"], reports=[r.name for r in collected["reports"]],
        export_files=["bills.csv"], approval_amounts=collected["approval_amounts"],
        due_work=collected["due_work"], attachment_types=collected["attachment_types"],
        owed_sources=collected["owed_sources"],
        name_columns=["supplier_bank.account_name", "purchase_order.requester"],
    )
    plugin = Plugin(manifest=manifest, kind="business-module", contracts=collected["contracts"],
                    services=services, reports=collected["reports"],
                    exports=[ExportFile("bills", "bills.csv", 80, export_files._bills)])
    plugin.title, plugin.adds, plugin.sends = "Purchases", "Supplier bills.", ""
    return manifest, plugin


_COLLECTED = _collect()
SERVICES = _COLLECTED["services"]
MANIFEST, PLUGIN = _build(_COLLECTED)

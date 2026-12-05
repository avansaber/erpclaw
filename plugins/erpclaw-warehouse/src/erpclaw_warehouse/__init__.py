"""The warehouse plugin: pick lists, picked lines, packages and their lines; tables, manifest and registration."""
from __future__ import annotations

from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, Source
from erpclaw_core.module_registry import join_modules
from erpclaw_core.plugins import Plugin

from .tables import TABLES

_BASE_CONTRACTS: list = []
_BASE_SERVICES: list = []
_BASE_AREAS: list = []
_BASE_TOOL_AREAS: dict = {}
_BASE_SERIES = ["PK", "PKG"]
_BASE_VOUCHER_TYPES: list = []
_BASE_POSTING_TYPES: dict = {}
_BASE_RIGHTS: dict = {}
_BASE_USES: list = []
_BASE_APPROVAL_AMOUNTS: list = []
_BASE_DOCUMENTS: list = []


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
    """Today's contracts, services and declarations, joined with each declaring module's own.

    The modules' CONTRACTS join the contracts, their SERVICES join both service lists, and their DECLARES join
    key by key: areas, tool_areas, series, voucher_types, posting_types, rights, uses, approval_amounts and
    documents. The manifest takes the keys it offers; every other joined key stays readable in the returned
    declares.
    """
    joined = gathered if gathered is not None else join_modules("erpclaw_warehouse")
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
    return {"contracts": contracts, "services": services, "areas": areas,
            "tool_areas": _merge("tool_areas", _BASE_TOOL_AREAS, declares),
            "series": _extend("series", _BASE_SERIES, declares),
            "voucher_types": _extend("voucher_types", _BASE_VOUCHER_TYPES, declares),
            "posting_types": _merge("posting_types", _BASE_POSTING_TYPES, declares),
            "rights": _merge("rights", _BASE_RIGHTS, declares),
            "uses": _extend("uses", _BASE_USES, declares),
            "approval_amounts": _extend("approval_amounts", _BASE_APPROVAL_AMOUNTS, declares),
            "documents": documents, "declares": declares}


_COLLECTED = _collect()
SERVICES = _COLLECTED["services"]

MANIFEST = Manifest(
    name="warehouse", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-warehouse",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026",
    depends={"stock": ">=0.1.5", "sales": ">=0.0.6"}, conflicts=[],
    owned_tables=[table.name for table in TABLES],
    contracts={c.name: c.effect for c in _COLLECTED["contracts"]}, calls=[],
    slots={}, voucher_types=_COLLECTED["voucher_types"],
    capabilities=Capabilities(network=[], files=[]), metrics=[],
    services=[ServiceDecl(name=s.name, effect=s.effect) for s in SERVICES],
    plugin_contract="plugin/5", tier="optional", series=_COLLECTED["series"],
    areas=_COLLECTED["areas"], tool_areas=_COLLECTED["tool_areas"],
    posting_types=_COLLECTED["posting_types"], rights=_COLLECTED["rights"],
    uses=_COLLECTED["uses"], approval_amounts=_COLLECTED["approval_amounts"],
    documents=_COLLECTED["documents"],
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=_COLLECTED["contracts"], services=SERVICES,
                title="Warehouse", adds="Tables for pick lists and packages in a warehouse; no commands.", sends="")

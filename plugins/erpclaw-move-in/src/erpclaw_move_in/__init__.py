"""The move-in plugin: customers, suppliers, items, open invoices and bills, opening stock and opening balances
from CSV files, each file on one card."""
from __future__ import annotations

from erpclaw_core.declarations import AreaDecl
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, Source
from erpclaw_core.module_registry import join_modules
from erpclaw_core.plugins import Plugin

from . import tables as _tables


def _build():
    """The manifest and the plugin from the joined modules: the core join reads each module of this package, in
    name order, and joins its contracts, its services and its declared manifest fields. This package registers
    nothing itself, so nothing is held back."""
    joined = join_modules("erpclaw_move_in", registered=frozenset())
    contracts = list(joined.contracts)
    services = list(joined.services)
    declared = dict(joined.declares)
    manifest = Manifest(
        name="move_in", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-move-in",
        licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
        engine=">=0.0.2", after_core_revision="0041", depends={}, conflicts=[],
        owned_tables=[_tables.batch.name, _tables.batch_row.name, _tables.signoff.name],
        contracts={contract.name: contract.effect for contract in contracts}, calls=[],
        slots={}, voucher_types=[],
        capabilities=Capabilities(network=[], files=[]), metrics=[],
        services=[ServiceDecl(name=service.name, effect=service.effect) for service in services],
        uses=declared.get("uses", []), tool_areas=declared.get("tool_areas", {}),
        rights=declared.get("rights", {}), approval_amounts=declared.get("approval_amounts", []),
        plugin_contract="plugin/5", tier="default", upload_types=["text/csv"],
        areas=[AreaDecl(
            key="move_in",
            words=("moving in from another system: customers, suppliers, items, open invoices and bills, "
                   "opening stock and opening balances from CSV files"),
            place=140)],
    )
    plugin = Plugin(
        manifest=manifest, kind="business-module", contracts=list(contracts), services=list(services),
        title="Move in",
        adds=("Bring customers, suppliers, items, open invoices and bills, opening stock and opening balances "
              "from CSV files, each file on one card."),
        sends="")
    return manifest, plugin


MANIFEST, PLUGIN = _build()

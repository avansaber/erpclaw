"""Currency plugin: dated exchange rates for foreign invoices and bills."""
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from . import tables as _tables  # noqa: F401  (registers currency_rate on the metadata)
from .rates import CONTRACT, SERVICES


MANIFEST = Manifest(
    name="currency", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-currency",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026", depends={}, conflicts=[], owned_tables=["currency_rate"],
    contracts={"set_exchange_rate": "write"}, calls=[],
    slots={}, voucher_types=[],
    capabilities=Capabilities(network=["api.frankfurter.dev"], files=[]), metrics=[],
    services=[ServiceDecl(name=s.name, effect=s.effect) for s in SERVICES],
    plugin_contract="plugin/5", tier="default",
    tool_areas={"set_exchange_rate": ToolPlace(area="ledger", place=60)},
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=[CONTRACT], services=SERVICES,
                title="Currency", adds="Exchange rates for foreign invoices and bills.",
                sends="Two currency codes and a date to Frankfurter for the reference rate.")

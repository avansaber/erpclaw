"""Exchange rates' installable schema."""
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, Source
from erpclaw_core.plugins import Plugin

from .rate import CONTRACT


MANIFEST = Manifest(
    name="exchange_rates", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-exchange-rates",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0001", depends={}, conflicts=[], owned_tables=[],
    contracts={"get_exchange_rate": "read"}, calls=[],
    slots={}, voucher_types=[],
    capabilities=Capabilities(network=["api.frankfurter.dev"], files=[]), metrics=[],
    plugin_contract="plugin/5",
    tool_areas={"get_exchange_rate": ToolPlace(area="ledger", place=70)},
)
PLUGIN = Plugin(manifest=MANIFEST, kind="connector", contracts=[CONTRACT], title="Exchange rates",
    adds="Looking up exchange rates.", sends="Two currency codes and a date. Nothing from your books.")

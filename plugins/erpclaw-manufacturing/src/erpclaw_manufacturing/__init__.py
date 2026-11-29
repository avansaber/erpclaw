"""Manufacturing's installable schema."""
from erpclaw_core.manifest import PUBLISHER, Capabilities, Events, Manifest, Source
from erpclaw_core.plugins import Plugin

from .tables import TABLES
from .contracts.bom import CONTRACT


MANIFEST = Manifest(
    name="manufacturing", version="0.0.2", publisher=PUBLISHER, distribution="erpclaw-manufacturing",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0015", depends={"stock": ">=0.1.4"}, conflicts=[],
    owned_tables=[table.name for table in TABLES], contracts={"mfg_bom_save": "write"}, calls=[],
    events=Events(emits=[], consumes=[]), slots={}, voucher_types=["mfg_completion"],
    capabilities=Capabilities(network=[], files=[]), metrics=[], uses=["stock.stock_on_hand"],
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=[CONTRACT])
PLUGIN.title, PLUGIN.adds, PLUGIN.sends = "Manufacturing", "Recipes for what each product is made of.", ""

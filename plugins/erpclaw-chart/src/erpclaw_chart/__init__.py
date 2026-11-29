"""Chart plugin: list the chart and add accounts."""
from erpclaw_core.manifest import PUBLISHER, Capabilities, Events, Manifest, Source
from erpclaw_core.plugins import Plugin

from .chart import ADD_ACCOUNT, LIST_ACCOUNTS


MANIFEST = Manifest(
    name="chart", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-chart",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026", depends={}, conflicts=[], owned_tables=[],
    contracts={"list_accounts": "read", "add_account": "write"}, calls=[],
    events=Events(emits=[], consumes=[]), slots={}, voucher_types=[],
    capabilities=Capabilities(network=[], files=[]), metrics=[],
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=[LIST_ACCOUNTS, ADD_ACCOUNT],
                title="Chart", adds="Adding accounts and listing the chart.", sends="")

"""Journal plugin: manual journal entries."""
from erpclaw_core.manifest import PUBLISHER, Capabilities, Events, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from . import numbers
from .journal import CONTRACT


MANIFEST = Manifest(
    name="journal", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-journal",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026", depends={}, conflicts=[], owned_tables=[],
    contracts={"record_journal": "write"}, calls=[],
    events=Events(emits=[], consumes=[]), slots={}, voucher_types=[],
    capabilities=Capabilities(network=[], files=[]), metrics=[],
    services=[ServiceDecl(name=numbers.SERVICE.name, effect=numbers.SERVICE.effect)],
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=[CONTRACT], services=[numbers.SERVICE],
    title="Journal", adds="Booking non-cash amounts by hand, as balanced journal entries.", sends="")

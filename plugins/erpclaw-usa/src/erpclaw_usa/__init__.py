"""USA country pack: US chart of accounts and checked state sales-tax rates."""
from erpclaw_core.manifest import PUBLISHER, Capabilities, Events, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from .setup_service import SERVICES


MANIFEST = Manifest(
    name="usa", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-usa",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026", depends={"tax": ">=0.0.1"}, conflicts=[], owned_tables=[],
    contracts={}, calls=[],
    events=Events(emits=[], consumes=[]), slots={}, voucher_types=[],
    capabilities=Capabilities(network=[], files=[]), metrics=[],
    services=[ServiceDecl(name=s.name, effect=s.effect) for s in SERVICES],
)
PLUGIN = Plugin(manifest=MANIFEST, kind="country-pack", contracts=[], title="United States", adds="", sends="",
                services=SERVICES)

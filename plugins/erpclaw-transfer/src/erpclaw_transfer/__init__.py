"""Transfer plugin: move money between bank and cash accounts."""
from erpclaw_core.manifest import PUBLISHER, Capabilities, Events, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from . import numbers
from .transfer import CONTRACT


MANIFEST = Manifest(
    name="transfer", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-transfer",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026", depends={}, conflicts=[], owned_tables=[],
    contracts={"record_transfer": "write"}, calls=[],
    events=Events(emits=[], consumes=[]), slots={}, voucher_types=["transfer"],
    capabilities=Capabilities(network=[], files=[]), metrics=[],
    services=[ServiceDecl(name=numbers.SERVICE.name, effect=numbers.SERVICE.effect)],
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=[CONTRACT], services=[numbers.SERVICE],
    title="Transfers", adds="Moving money between bank and cash accounts.", sends="")

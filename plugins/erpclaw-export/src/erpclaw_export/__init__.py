"""Export plugin: all books data as a ZIP of CSV files."""
from erpclaw_core.manifest import PUBLISHER, Capabilities, Events, Manifest, Source
from erpclaw_core.plugins import Plugin

from .export import CONTRACT


MANIFEST = Manifest(
    name="export", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-export",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026", depends={}, conflicts=[], owned_tables=[],
    contracts={"export_books": "read"}, calls=[],
    events=Events(emits=[], consumes=[]), slots={}, voucher_types=[],
    capabilities=Capabilities(network=[], files=["exports/"]), metrics=[],
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=[CONTRACT],
                title="Export", adds="Exporting all books data as files.", sends="")

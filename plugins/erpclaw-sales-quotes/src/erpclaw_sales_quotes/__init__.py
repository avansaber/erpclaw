"""Sales quotes plugin: quote a customer, change the quote, list quotes. A quote never posts."""
from erpclaw_core.manifest import PUBLISHER, Capabilities, Events, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from .contracts import CONTRACTS, SERVICES as _READ_AND_ORDER
from .service import CANCEL_SERVICES

# get_estimate and mark_ordered for the conversion; invoice_estimate and reopen_estimate for the cancel of a
# converted invoice, which gives its quote back
SERVICES = _READ_AND_ORDER + CANCEL_SERVICES


MANIFEST = Manifest(
    name="sales_quotes", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-sales-quotes",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026", depends={}, conflicts=[],
    owned_tables=["sales_estimate", "sales_estimate_line", "sales_estimate_conversion"],  # the conversion record
    contracts={c.name: c.effect for c in CONTRACTS}, calls=[],
    events=Events(emits=[], consumes=[]), slots={}, voucher_types=[],
    capabilities=Capabilities(network=[], files=[]), metrics=[],
    services=[ServiceDecl(name=s.name, effect=s.effect) for s in SERVICES],
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=CONTRACTS, title="Sales quotes",
    adds="Quote customers: create, change and list quotes.", sends="", services=SERVICES)

"""Sales quotes plugin: quote a customer, change the quote, list quotes. A quote never posts."""
from erpclaw_core.declarations import AreaDecl, ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, Source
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
    slots={}, voucher_types=[],
    attachment_types=["sales_estimate"],
    capabilities=Capabilities(network=[], files=[]), metrics=[],
    services=[ServiceDecl(name=s.name, effect=s.effect) for s in SERVICES],
    plugin_contract="plugin/5", tier="default", series=["EST"],
    areas=[AreaDecl(key="quotes_orders", words="quotes (estimates) and sales orders", place=30)],
    tool_areas={"create_estimate": ToolPlace(area="quotes_orders", place=10),
                "change_estimate": ToolPlace(area="quotes_orders", place=20),
                "get_estimate": ToolPlace(area="quotes_orders", place=30),
                "list_estimates": ToolPlace(area="quotes_orders", place=40)},
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=CONTRACTS, title="Sales quotes",
    adds="Quote customers: create, change and list quotes.", sends="", services=SERVICES)

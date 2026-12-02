"""Sales documents plugin: customer statements and invoice documents."""
from erpclaw_core.declarations import DocumentDecl, ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from .documents import CONTRACT as INVOICE_DOCUMENT
from .documents import ESTIMATE_CONTRACT as ESTIMATE_DOCUMENT
from .documents import SERVICES
from .statements import CONTRACT as CUSTOMER_STATEMENT


MANIFEST = Manifest(
    name="sales_documents", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-sales-documents",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026", depends={"sales": ">=0.0.6", "sales_quotes": ">=0.0.1"},
    conflicts=[], owned_tables=[],
    contracts={"get_customer_statement": "read", "get_invoice_document": "read",
               "get_estimate_document": "read"}, calls=[],
    slots={}, voucher_types=[],
    capabilities=Capabilities(network=[], files=[]), metrics=[],
    uses=["sales.invoice_tax", "sales_quotes.get_estimate"],
    services=[ServiceDecl(name=s.name, effect=s.effect) for s in SERVICES],
    plugin_contract="plugin/5", tier="default",
    tool_areas={"get_invoice_document": ToolPlace(area="invoices", place=90),
                "get_customer_statement": ToolPlace(area="customers_items", place=50),
                "get_estimate_document": ToolPlace(area="quotes_orders", place=70)},
    documents=[DocumentDecl(kind="invoice", series="INV", model="invoice_model"),
               DocumentDecl(kind="credit_note", series="CN", model="credit_note_model"),
               DocumentDecl(kind="estimate", series="EST", model="estimate_model")],
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module",
                contracts=[CUSTOMER_STATEMENT, INVOICE_DOCUMENT, ESTIMATE_DOCUMENT],
                title="Sales documents", adds="Customer statements and invoice documents.", sends="",
                services=SERVICES)

"""Sales documents plugin: customer statements, invoice documents, order confirmations and delivery notes."""
from erpclaw_core.declarations import DocumentDecl, ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from .documents import CONTRACT as INVOICE_DOCUMENT
from .documents import ESTIMATE_CONTRACT as ESTIMATE_DOCUMENT
from .documents import SERVICES as DOCUMENT_SERVICES
from .order_documents import DELIVERY_CONTRACT as DELIVERY_NOTE_DOCUMENT
from .order_documents import ORDER_CONTRACT as SALES_ORDER_DOCUMENT
from .order_documents import SERVICES as ORDER_SERVICES
from .statements import CONTRACT as CUSTOMER_STATEMENT

SERVICES = [*DOCUMENT_SERVICES, *ORDER_SERVICES]

MANIFEST = Manifest(
    name="sales_documents", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-sales-documents",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026", depends={"sales": ">=0.0.6", "sales_quotes": ">=0.0.1"},
    conflicts=[], owned_tables=[],
    contracts={"get_customer_statement": "read", "get_invoice_document": "read",
               "get_estimate_document": "read", "get_sales_order_document": "read",
               "get_delivery_note_document": "read"}, calls=[],
    slots={}, voucher_types=[],
    capabilities=Capabilities(network=[], files=[]), metrics=[],
    uses=["sales.invoice_tax", "sales.invoice_document", "sales.credit_note_document",
              "sales.estimate_billing", "sales.order_document", "sales.tax_words", "sales.delivery_document",
              "sales.statement_rows", "sales_quotes.get_estimate", "payments.pay_link_note?"],
    services=[ServiceDecl(name=s.name, effect=s.effect) for s in SERVICES],
    plugin_contract="plugin/6", tier="default",
    tool_areas={"get_invoice_document": ToolPlace(area="invoices", place=90),
                "get_customer_statement": ToolPlace(area="customers_items", place=50),
                "get_estimate_document": ToolPlace(area="quotes_orders", place=70),
                "get_sales_order_document": ToolPlace(area="quotes_orders", place=130),
                "get_delivery_note_document": ToolPlace(area="quotes_orders", place=140)},
    documents=[DocumentDecl(kind="invoice", series="INV", model="invoice_model"),
               DocumentDecl(kind="credit_note", series="CN", model="credit_note_model"),
               DocumentDecl(kind="estimate", series="EST", model="estimate_model"),
               DocumentDecl(kind="sales_order", series="SO", model="sales_order_model"),
               DocumentDecl(kind="delivery_note", series="DN", model="delivery_note_model")],
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module",
                contracts=[CUSTOMER_STATEMENT, INVOICE_DOCUMENT, ESTIMATE_DOCUMENT, SALES_ORDER_DOCUMENT,
                           DELIVERY_NOTE_DOCUMENT],
                title="Sales documents",
                adds=("Customer statements, and the documents of invoices, credit notes, quotes, order confirmations "
                      "and delivery notes."),
                sends="",
                services=SERVICES)

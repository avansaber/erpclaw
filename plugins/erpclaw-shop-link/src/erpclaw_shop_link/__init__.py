"""Invoices, payments and refunds from the owner's WooCommerce shop."""
from erpclaw_core.declarations import AreaDecl, DueWork, Poll, ToolPlace
from erpclaw_core.manifest import Capabilities, Manifest, PUBLISHER, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from . import due_work, fetch, tables
from .contracts import close, post_orders, post_refunds, setup

CONTRACTS = [setup.SETUP, fetch.FETCH, due_work.LIST, post_orders.POST, post_refunds.POST, close.CLOSE]
SERVICES = [due_work.SERVICE]
PLACES = (10, 20, 30, 40, 50, 70)
MANIFEST = Manifest(
    name="shop_link", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-shop-link",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0048", tier="optional", plugin_contract="plugin/6",
    depends={"sales": ">=0.0.1"}, conflicts=[], calls=[], slots={}, metrics=[],
    owned_tables=[table.name for table in tables.TABLES],
    state_tables=[table.name for table in (*tables.ROWS.values(), tables.fetch_day)],
    contracts={c.name: c.effect for c in CONTRACTS},
    services=[ServiceDecl(name=s.name, effect=s.effect) for s in SERVICES],
    uses=["sales.preview_make_invoice", "sales.make_invoice", "sales.preview_customer_payment",
          "sales.make_customer_payment", "sales.preview_make_credit_note", "sales.make_credit_note",
          "stock.issue?", "stock.return_in?"],
    areas=[AreaDecl(key="shop_link", words="orders and refunds from your online shop", place=240)],
    tool_areas={c.name: ToolPlace(area="shop_link", place=place) for c, place in zip(CONTRACTS, PLACES)},
    capabilities=Capabilities(network=[], files=[]), person_host=True, key_names=["shop_link_key"],
    key_header="Authorization", planned_areas=["planned.connector.shopify"],
    poll=Poll(read="fetch_shop_orders", calls=1, seconds=60), due_work=[DueWork(service="due_work")],
    voucher_types=[], approval_amounts=["post_shop_orders", "post_shop_refunds"],
)
PLUGIN = Plugin(manifest=MANIFEST, kind="connector", contracts=CONTRACTS, services=SERVICES, title="Online shop",
                adds="Orders from your own online shop, at the shop's prices, with their payments and returns.",
                sends="The shop host you name gets your shop key and the dates asked; nothing from your books.")

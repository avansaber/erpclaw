"""Sell at the counter and count its cash drawer."""
from erpclaw_core.declarations import AreaDecl, PostingType, RoleDecl, ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from .contracts import CONTRACTS
from . import numbers, receipt, reports, till_taxes
from .tables import TABLES

SERVICES = [receipt.SERVICE, numbers.SERVICE, till_taxes.SERVICE]
MANIFEST = Manifest(
    name="pos", version="0.0.2", publisher=PUBLISHER, distribution="erpclaw-pos",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0015", depends={"sales": ">=0.0.1"}, conflicts=[],
    owned_tables=[table.name for table in TABLES], contracts={c.name: c.effect for c in CONTRACTS}, calls=[],
    slots={}, voucher_types=["pos_rounding", "pos_session_close"], capabilities=Capabilities(network=[], files=[]),
    metrics=[], uses=["sales.preview_make_invoice", "sales.make_invoice", "sales.preview_customer_payment",
                      "sales.make_customer_payment", "sales.list_prices", "sales.unit_doubts", "stock.resolve_barcode?",
                      "stock.list_warehouses?", "stock.issue?", "sales.preview_make_credit_note", "sales.make_credit_note", "stock.return_in?",
                      "tax.compute?", "tax.items_without_tax?", "*.voucher_numbers?"],
    services=[ServiceDecl(name=s.name, effect=s.effect) for s in SERVICES],
    plugin_contract="plugin/6", tier="optional", series=["PS", "CS"], documents=[receipt.DOCUMENT],
    reports=[reports.REPORT.name], approval_amounts=["record_counter_sale", "close_till_session", "return_counter_sale"],
    areas=[AreaDecl(key="pos", words="counter sales, tills and cash sessions", place=230)],
    tool_areas={c.name: ToolPlace(area="pos", place=i * 10) for i, c in enumerate(CONTRACTS, 1)},
    account_roles=[RoleDecl(name="pos_rounding_gain", root="income", side="credit"),
                   RoleDecl(name="pos_rounding_loss", root="expense", side="debit"),
                   RoleDecl(name="pos_over_short", root="expense", side="debit")],
    posting_types={"pos_rounding": PostingType(moves="protected", label="a counter sale's cash rounding",
                                                undo="return the sale", undo_action="return_counter_sale"),
                   "pos_session_close": PostingType(moves="protected", label="a till session's counted difference",
                                                     undo="correct it with a journal entry")},
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=CONTRACTS, services=SERVICES, reports=[reports.REPORT])
PLUGIN.title = "Point of sale app"
PLUGIN.adds = "A till for the counter: sell, take cash or card, give change, and count the till at the end of the day."
PLUGIN.sends = ""

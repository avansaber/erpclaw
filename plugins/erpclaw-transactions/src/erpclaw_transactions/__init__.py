"""Transactions: list ledger lines, and move one line to another account."""
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from . import moved_lines, numbers
from .listing import CONTRACT as LIST_CONTRACT
from .recategorize import CONTRACT as RECATEGORIZE_CONTRACT


MANIFEST = Manifest(
    name="transactions", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-transactions",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026", depends={}, conflicts=[], owned_tables=[],
    contracts={"list_transactions": "read", "recategorize_transaction": "write"}, calls=[],
    slots={}, voucher_types=[],
    capabilities=Capabilities(network=[], files=[]), metrics=[],
    uses=["sales.voucher_numbers?", "purchases.voucher_numbers?", "stock.voucher_numbers?",
          "expenses.voucher_numbers?", "journal.voucher_numbers?", "tax.voucher_numbers?",
          "transfer.voucher_numbers?"],
    services=[ServiceDecl(name=numbers.SERVICE.name, effect=numbers.SERVICE.effect),
              ServiceDecl(name=moved_lines.SERVICE.name, effect=moved_lines.SERVICE.effect)],
    plugin_contract="plugin/5", tier="default",
    tool_areas={"list_transactions": ToolPlace(area="ledger", place=40),
                "recategorize_transaction": ToolPlace(area="ledger", place=50)},
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module",
                contracts=[LIST_CONTRACT, RECATEGORIZE_CONTRACT], services=[numbers.SERVICE, moved_lines.SERVICE],
                title="Transactions", adds="Lists of ledger lines, and moving one line to another account.",
                sends="")

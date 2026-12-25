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
    uses=["*.voucher_numbers?", "budgets.spend_left?", "budgets.check_spend?",
          "fixed_assets.disposals_of_posting?", "payroll_import.links_of_posting?", "stock.landed_costs_of_bill?"],
    services=[ServiceDecl(name=numbers.SERVICE.name, effect=numbers.SERVICE.effect),
              ServiceDecl(name=moved_lines.SERVICE.name, effect=moved_lines.SERVICE.effect),
              ServiceDecl(name=moved_lines.LINE_SERVICE.name, effect=moved_lines.LINE_SERVICE.effect),
              ServiceDecl(name=moved_lines.CHAIN_SERVICE.name, effect=moved_lines.CHAIN_SERVICE.effect)],
    plugin_contract="plugin/6", tier="default",
    tool_areas={"list_transactions": ToolPlace(area="ledger", place=40),
                "recategorize_transaction": ToolPlace(area="ledger", place=50)},
    approval_amounts=["recategorize_transaction"],
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module",
                contracts=[LIST_CONTRACT, RECATEGORIZE_CONTRACT],
                services=[numbers.SERVICE, moved_lines.SERVICE, moved_lines.LINE_SERVICE,
                          moved_lines.CHAIN_SERVICE],
                title="Transactions", adds="Lists of ledger lines, and moving one line to another account.",
                sends="")

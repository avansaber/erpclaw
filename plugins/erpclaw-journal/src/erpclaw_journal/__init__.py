"""Journal plugin: manual journal entries."""
from erpclaw_core.declarations import AreaDecl, ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from . import numbers
from .entry_service import SERVICES as ENTRY_SERVICES
from .journal import CONTRACT
from .reverse_entry import CONTRACT as REVERSE_CONTRACT


MANIFEST = Manifest(
    name="journal", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-journal",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026", depends={}, conflicts=[], owned_tables=[],
    contracts={"record_journal": "write", "reverse_journal": "write"}, calls=[],
    slots={}, voucher_types=[],
    capabilities=Capabilities(network=[], files=[]), metrics=[],
    services=[ServiceDecl(name=s.name, effect=s.effect) for s in [numbers.SERVICE, *ENTRY_SERVICES]],
    uses=["transactions.move_journals?", "bank.unlink_voucher?", "budgets.spend_left?", "budgets.check_spend?",
          "fixed_assets.disposals_of_posting?",
          "payroll_import.links_of_posting?", "transactions.line_chain?", "purchases.voucher_numbers?",
          "stock.landed_costs_of_bill?"], rights={"reverse_journal": "reverse"},
    plugin_contract="plugin/6", tier="default",
    areas=[AreaDecl(key="ledger", words="journal entries, the chart of accounts, ledger lines, exchange rates",
                    place=100)],
    tool_areas={"record_journal": ToolPlace(area="ledger", place=10),
                "reverse_journal": ToolPlace(area="ledger", place=500)},
    approval_amounts=["record_journal", "reverse_journal"],
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=[CONTRACT, REVERSE_CONTRACT],
    services=[numbers.SERVICE, *ENTRY_SERVICES],
    title="Journal", adds="Booking non-cash amounts by hand, as balanced journal entries.", sends="")

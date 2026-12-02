"""Bank plugin: bank accounts, statements and reconciliation."""
from erpclaw_core.contracts import Service
from erpclaw_core.declarations import AreaDecl, ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from . import tables as _tables  # noqa: F401  (registers the bank tables)
from .bank_accounts import CONTRACT
from .default_account import DefaultAccountIn, DefaultAccountOut, default_account as run_default_account
from .feed_lines import SERVICES as FEED_LINE_SERVICES
from .reconcile import EXPLAIN_DIFFERENCE_CONTRACT, RECONCILE_ACCOUNT_CONTRACT
from .statements import IMPORT_STATEMENT_CONTRACT, LIST_STATEMENTS_CONTRACT
from .unlink import UNLINK_VOUCHER


SERVICES = [
    Service("default_account", "read", DefaultAccountIn, DefaultAccountOut, run_default_account),
    UNLINK_VOUCHER,
    *FEED_LINE_SERVICES,
]

MANIFEST = Manifest(
    name="bank", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-bank",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0001", depends={}, conflicts=[],
    owned_tables=["bank_account_detail", "bank_statement", "bank_statement_line",
                  "bank_line_link", "bank_reconcile_run"],
    contracts={"add_bank_account": "write", "import_statement": "write", "list_statements": "read",
               "reconcile_account": "write", "explain_difference": "read"}, calls=[],
    slots={}, voucher_types=[],
    capabilities=Capabilities(network=[], files=[]), metrics=[],
    services=[ServiceDecl(name=s.name, effect=s.effect) for s in SERVICES],
    plugin_contract="plugin/5", tier="default",
    areas=[AreaDecl(key="bank", words="bank and cash accounts, statements, reconciling, transfers", place=80)],
    tool_areas={"add_bank_account": ToolPlace(area="bank", place=10),
                "import_statement": ToolPlace(area="bank", place=30),
                "list_statements": ToolPlace(area="bank", place=40),
                "reconcile_account": ToolPlace(area="bank", place=50),
                "explain_difference": ToolPlace(area="bank", place=60)},
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module",
    contracts=[CONTRACT, IMPORT_STATEMENT_CONTRACT, LIST_STATEMENTS_CONTRACT,
               RECONCILE_ACCOUNT_CONTRACT, EXPLAIN_DIFFERENCE_CONTRACT], title="Bank",
    adds="Adding bank accounts, importing statements, and reconciling them.",
    services=SERVICES)

"""Chart plugin: list the chart, add accounts and change an account's role."""
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from .chart import ADD_ACCOUNT, CHANGE_ACCOUNT, LIST_ACCOUNTS
from .chart_file import SERVICES as CHART_FILE_SERVICES


MANIFEST = Manifest(
    name="chart", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-chart",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026", depends={}, conflicts=[], owned_tables=[],
    contracts={"list_accounts": "read", "add_account": "write", "change_account": "write"}, calls=[],
    slots={}, voucher_types=[],
    capabilities=Capabilities(network=[], files=[]), metrics=[],
    plugin_contract="plugin/5", tier="default",
    tool_areas={"add_account": ToolPlace(area="ledger", place=20),
                "change_account": ToolPlace(area="ledger", place=25),
                "list_accounts": ToolPlace(area="ledger", place=30)},
    services=[ServiceDecl(name=service.name, effect=service.effect) for service in CHART_FILE_SERVICES],
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=[LIST_ACCOUNTS, ADD_ACCOUNT, CHANGE_ACCOUNT],
                services=list(CHART_FILE_SERVICES),
                title="Chart", adds="Adding and changing accounts and listing the chart.", sends="")

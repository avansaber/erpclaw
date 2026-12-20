"""The Budgets app keeps monthly expense budgets and compares them with spending."""
from erpclaw_core.declarations import AreaDecl, DueWork, ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from .contracts.budget import CONTRACTS
from .read import LIST
from .reports import ACTUAL, REPORT
from .services import SERVICES as SPEND_SERVICES
from .tables import TABLES
from .warnings import DUE, LIST_WARNINGS

TOOLS = [*CONTRACTS, LIST, ACTUAL, LIST_WARNINGS]
SERVICES = [*SPEND_SERVICES, DUE]

MANIFEST = Manifest(
    name="budgets", version="0.0.2", publisher=PUBLISHER, distribution="erpclaw-budgets",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0031", depends={}, conflicts=[],
    owned_tables=[t.name for t in TABLES], contracts={c.name: c.effect for c in TOOLS},
    calls=[], slots={}, voucher_types=[], capabilities=Capabilities(network=[], files=[]), metrics=[],
    plugin_contract="plugin/6", tier="optional", series=["BUD"], planned_areas=["planned.budgets"],
    uses=["reports.account_sums?"], reports=[REPORT.name],
    services=[ServiceDecl(name=s.name, effect=s.effect) for s in SERVICES],
    due_work=[DueWork(service=DUE.name, batches=[])],
    areas=[AreaDecl(key="budgets", words="expense budgets and actual spending", place=250)],
    tool_areas={c.name: ToolPlace(area="budgets", place=i * 10) for i, c in enumerate(TOOLS, 1)},
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=TOOLS, reports=[REPORT],
                services=SERVICES)
PLUGIN.title = "Budgets app"
PLUGIN.adds = "A budget per account and year, by month, and how spending stands against it."
PLUGIN.sends = ""

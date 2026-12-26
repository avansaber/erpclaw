"""The Projects app records projects, tasks and time."""
from erpclaw_core.declarations import AreaDecl, ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from .contracts import CONTRACTS
from .jobs import SERVICE
from .reports import JOB_COST
from .tables import TABLES

MANIFEST = Manifest(
    name="projects", version="0.0.2", publisher=PUBLISHER, distribution="erpclaw-projects",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0040", depends={}, conflicts=[],
    owned_tables=[table.name for table in TABLES], contracts={contract.name: contract.effect for contract in CONTRACTS},
    calls=[], slots={}, voucher_types=[], capabilities=Capabilities(network=[], files=[]), metrics=[],
    plugin_contract="plugin/6", tier="optional", series=["PRJ", "TE", "PB"], planned_areas=["planned.projects"],
    uses=["core.preview_dimension_value?", "core.make_dimension_value?", "sales.preview_make_invoice?",
          "sales.make_invoice?", "sales.invoice_state?", "sales.untagged_invoices?", "reports.account_sums?"],
    approval_amounts=["bill_project_time"], reports=[JOB_COST.name],
    services=[ServiceDecl(name=SERVICE.name, effect=SERVICE.effect)],
    areas=[AreaDecl(key="projects", words="projects, tasks, time, billing of time and job cost", place=190)],
    tool_areas={
        "add_project": ToolPlace(area="projects", place=10),
        "change_project": ToolPlace(area="projects", place=20),
        "list_projects": ToolPlace(area="projects", place=30),
        "get_project": ToolPlace(area="projects", place=40),
        "close_project": ToolPlace(area="projects", place=50),
        "add_task": ToolPlace(area="projects", place=60),
        "record_time": ToolPlace(area="projects", place=70),
        "list_time": ToolPlace(area="projects", place=80),
        "cancel_time": ToolPlace(area="projects", place=90),
        "bill_project_time": ToolPlace(area="projects", place=100),
        "list_project_billings": ToolPlace(area="projects", place=110),
    },
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=CONTRACTS, reports=[JOB_COST],
                services=[SERVICE])
PLUGIN.title = "Projects and time app"
PLUGIN.adds = ("Projects and tasks, with time at a bill rate and a cost rate. "
               "You can use a project tag on bill and expense lines.")
PLUGIN.sends = ""

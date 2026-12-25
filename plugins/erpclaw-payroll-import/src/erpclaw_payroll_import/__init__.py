"""The Payroll import app: provider maps and one balanced entry per pay run."""
from erpclaw_core.declarations import AreaDecl, ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, PostingType, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from .contracts import CONTRACTS
from .map_reads import SERVICES as MAP_SERVICES
from .numbers import SERVICES as NUMBER_SERVICES
from .services import SERVICES as LINK_SERVICES
from .tables import TABLES

SERVICES = [*NUMBER_SERVICES, *LINK_SERVICES, *MAP_SERVICES]

MANIFEST = Manifest(
    name="payroll_import", version="0.0.3", publisher=PUBLISHER, distribution="erpclaw-payroll-import",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0040", depends={}, conflicts=[],
    owned_tables=[table.name for table in TABLES],
    contracts={contract.name: contract.effect for contract in CONTRACTS},
    calls=[], slots={}, voucher_types=["payroll_run"],
    posting_types={"payroll_run": PostingType(moves="protected", label="a pay run",
                                              undo="reverse the pay run",
                                              undo_action="reverse_pay_run")},
    capabilities=Capabilities(network=[], files=[]), metrics=[],
    services=[ServiceDecl(name=service.name, effect=service.effect) for service in SERVICES],
    approval_amounts=["import_pay_run", "reverse_pay_run", "link_pay_run_payment",
                      "unlink_pay_run_payment"],
    rights={"reverse_pay_run": "reverse", "unlink_pay_run_payment": "reverse"},
    plugin_contract="plugin/6", tier="optional", series=["PR"],
    name_columns=["pay_map.provider", "pay_run.provider"],
    uses=["move_in.read_csv?", "chart.insert_accounts?", "budgets.spend_left?", "budgets.check_spend?"],
    areas=[AreaDecl(key="payroll_import",
                    words="a payroll provider's pay runs and their account map", place=220)],
    tool_areas={
        "set_payroll_map": ToolPlace(area="payroll_import", place=10),
        "list_payroll_map": ToolPlace(area="payroll_import", place=20),
        "import_pay_run": ToolPlace(area="payroll_import", place=30),
        "list_pay_runs": ToolPlace(area="payroll_import", place=40),
        "get_pay_run": ToolPlace(area="payroll_import", place=50),
        "reverse_pay_run": ToolPlace(area="payroll_import", place=60),
        "link_pay_run_payment": ToolPlace(area="payroll_import", place=70),
        "unlink_pay_run_payment": ToolPlace(area="payroll_import", place=80),
    },
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=CONTRACTS, services=SERVICES)
PLUGIN.title = "Payroll import"
PLUGIN.adds = ("Import a payroll provider's journal: one balanced entry per pay run, "
               "at the provider's amounts. It runs no payroll.")
PLUGIN.sends = ""

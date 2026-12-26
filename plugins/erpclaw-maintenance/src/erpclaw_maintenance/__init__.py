"""Maintenance equipment, service requests and preventive schedules."""
from erpclaw_core.declarations import AreaDecl, DueWork, PostingType, ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from .contracts.billing import CONTRACTS as BILLING
from .contracts.equipment import CONTRACTS as EQUIPMENT
from .contracts.request import CONTRACTS as REQUESTS
from .contracts.schedule import CONTRACTS as SCHEDULES
from .contracts.visit import CONTRACTS as VISITS
from .due_work import OPEN_WORK, REPORT, SERVICE
from .numbers import ISSUE_VOUCHER, SERVICE as VOUCHER_NUMBERS
from .tables import TABLES

CONTRACTS = [*EQUIPMENT, *REQUESTS, *SCHEDULES, *VISITS, *BILLING]
SERVICES = [SERVICE, OPEN_WORK, VOUCHER_NUMBERS]

MANIFEST = Manifest(
    name="maintenance", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-maintenance",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0048", depends={}, conflicts=[],
    owned_tables=[table.name for table in TABLES], contracts={contract.name: contract.effect for contract in CONTRACTS},
    calls=[], slots={}, voucher_types=[ISSUE_VOUCHER], capabilities=Capabilities(network=[], files=[]), metrics=[],
    plugin_contract="plugin/6", tier="optional", planned_areas=["planned.maintenance"],
    areas=[AreaDecl(key="maintenance", words="equipment, service requests, preventive schedules and service visits",
                    place=170)],
    tool_areas={
        "add_equipment": ToolPlace(area="maintenance", place=10),
        "list_equipment": ToolPlace(area="maintenance", place=20),
        "change_equipment": ToolPlace(area="maintenance", place=30),
        "record_maintenance_request": ToolPlace(area="maintenance", place=40),
        "list_maintenance_requests": ToolPlace(area="maintenance", place=50),
        "close_maintenance_request": ToolPlace(area="maintenance", place=60),
        "add_preventive_schedule": ToolPlace(area="maintenance", place=70),
        "list_preventive_schedules": ToolPlace(area="maintenance", place=80),
        "change_preventive_schedule": ToolPlace(area="maintenance", place=90),
        "record_service_visit": ToolPlace(area="maintenance", place=100),
        "list_service_visits": ToolPlace(area="maintenance", place=110),
        "get_service_visit": ToolPlace(area="maintenance", place=120),
        "bill_service_visit": ToolPlace(area="maintenance", place=130),
        "issue_service_visit_parts": ToolPlace(area="maintenance", place=140),
        "cancel_service_visit": ToolPlace(area="maintenance", place=150),
    },
    series=["EQ", "MRQ", "MPS", "MSV"],
    posting_types={ISSUE_VOUCHER: PostingType(moves="protected", label="a service visit parts issue",
                                           undo="cancel the service visit", undo_action="cancel_service_visit")},
    approval_amounts=["bill_service_visit", "issue_service_visit_parts", "cancel_service_visit"],
    uses=["sales.preview_make_invoice?", "sales.make_invoice?", "sales.invoice_state?", "sales.list_prices?",
          "stock.preview_issue?",
          "stock.issue?", "stock.resolve_barcode?", "stock.list_warehouses?", "stock.preview_reverse?",
          "stock.reverse_movements?", "stock.serial_status?"],
    services=[ServiceDecl(name=service.name, effect=service.effect) for service in SERVICES],
    open_work=OPEN_WORK.name,
    due_work=[DueWork(service=SERVICE.name)],
    reports=[REPORT.name],
)

PLUGIN = Plugin(
    manifest=MANIFEST, kind="business-module", contracts=CONTRACTS, services=SERVICES, reports=[REPORT],
    title="Maintenance app",
    adds=("Equipment records, service requests, preventive schedules and service visits. "
          "Bill visits through Sales, issue warranty parts from Stock and reverse those issues when cancelling visits."),
    sends="",
)

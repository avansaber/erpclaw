"""Manufacturing's installable schema: bills of materials, kits built from them and unbuilt again, and work orders
made, released, completed in parts, closed and cancelled, with their traveler and the open-orders report; the work
centers and operations a bill of materials lists, whose cost a work order freezes at its release and takes into its
finished goods completion by completion."""
from erpclaw_core.declarations import AreaDecl, PostingType, ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from .tables import TABLES
from .contracts.bom import CONTRACT, with_operations
from .contracts.kit import CONTRACTS as KIT_CONTRACTS
from .contracts.work_order import CONTRACTS as WORK_ORDER_CONTRACTS
from .contracts.operation import CONTRACTS as OPERATION_CONTRACTS
from .contracts.time_log import CONTRACTS as TIME_LOG_CONTRACTS
from .contracts.work_center import CONTRACTS as WORK_CENTER_CONTRACTS
from .contracts.planning import CONTRACTS as PLANNING_CONTRACTS
from . import numbers, open_orders, planning, quality_work_order_read, traveler

CONTRACTS = [CONTRACT, *with_operations(KIT_CONTRACTS), *WORK_ORDER_CONTRACTS, *WORK_CENTER_CONTRACTS,
             *OPERATION_CONTRACTS, *PLANNING_CONTRACTS, *TIME_LOG_CONTRACTS]
SERVICES = [numbers.SERVICE, traveler.SERVICE, planning.SERVICE, quality_work_order_read.SERVICE]
REPORTS = open_orders.REPORTS
USES = ["stock.stock_on_hand", "stock.entry_marks", "stock.consume", "stock.preview_consume", "stock.receive_at_value",
        "stock.preview_receive_at_value", "stock.reverse_consumed", "stock.preview_reverse_consumed",
        "stock.return_out", "stock.preview_return_out",
        # a named bin goes down (a component) or up (a kit, finished goods) with its entry, through the bin move
        "stock.move_bin_stock", *planning.USES]

MANIFEST = Manifest(
    name="manufacturing", version="0.0.2", publisher=PUBLISHER, distribution="erpclaw-manufacturing",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0015", depends={"stock": ">=0.1.4"}, conflicts=[],
    owned_tables=[table.name for table in TABLES], contracts={c.name: c.effect for c in CONTRACTS}, calls=[],
    slots={}, voucher_types=["mfg_completion", "mfg_kit_build", "mfg_kit_unbuild"],
    capabilities=Capabilities(network=[], files=[]), metrics=[], uses=USES,
    services=[ServiceDecl(name=s.name, effect=s.effect) for s in SERVICES],
    plugin_contract="plugin/6", series=["KB", "WO"], documents=[traveler.DOCUMENT],
    reports=[report.name for report in REPORTS],
    areas=[AreaDecl(key="manufacturing", words="recipes (bills of materials), kit builds, work orders and work centers",
                    place=78)],
    tool_areas={"mfg_bom_save": ToolPlace(area="manufacturing", place=10),
                "list_boms": ToolPlace(area="manufacturing", place=20),
                "get_bom": ToolPlace(area="manufacturing", place=30),
                "build_kit": ToolPlace(area="manufacturing", place=40),
                "unbuild_kit": ToolPlace(area="manufacturing", place=50),
                "create_work_order": ToolPlace(area="manufacturing", place=60),
                "release_work_order": ToolPlace(area="manufacturing", place=70),
                "complete_work_order": ToolPlace(area="manufacturing", place=80),
                "close_work_order": ToolPlace(area="manufacturing", place=90),
                "cancel_work_order": ToolPlace(area="manufacturing", place=100),
                "add_work_center": ToolPlace(area="manufacturing", place=110),
                "change_work_center": ToolPlace(area="manufacturing", place=120),
                "archive_work_center": ToolPlace(area="manufacturing", place=130),
                "list_work_centers": ToolPlace(area="manufacturing", place=140),
                "add_operation": ToolPlace(area="manufacturing", place=150),
                "list_operations": ToolPlace(area="manufacturing", place=160),
                "list_planned_work_orders": ToolPlace(area="manufacturing", place=170),
                "create_planned_work_orders": ToolPlace(area="manufacturing", place=180),
                "set_planning_settings": ToolPlace(area="manufacturing", place=190),
                "record_time_log": ToolPlace(area="manufacturing", place=200),
                "list_time_logs": ToolPlace(area="manufacturing", place=210)},
    posting_types={
        "mfg_completion": PostingType(moves="protected", label="a work order completion",
                                      undo="cancel the work order", undo_action="cancel_work_order"),
        "mfg_kit_build": PostingType(moves="protected", label="a kit build", undo="unbuild the kit",
                                     undo_action="unbuild_kit"),
        "mfg_kit_unbuild": PostingType(moves="protected", label="a kit unbuild", undo="build the kit again",
                                       undo_action="build_kit"),
    },
    approval_amounts=["build_kit", "unbuild_kit", "complete_work_order", "cancel_work_order"],
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=CONTRACTS, services=SERVICES,
                reports=list(REPORTS))
PLUGIN.title, PLUGIN.adds, PLUGIN.sends = "Manufacturing", "Recipes for what each product is made of.", ""

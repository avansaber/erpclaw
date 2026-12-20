"""Quality inspections, certificates and non-conformances."""
from erpclaw_core.declarations import AreaDecl, ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, Source
from erpclaw_core.plugins import Plugin

from .contracts import APP, ATTACHMENT_TYPE, action, certificate, inspection, non_conformance, template
from .reports import REPORTS
from .tables import TABLES

CONTRACTS = [*template.CONTRACTS, *inspection.CONTRACTS, *certificate.CONTRACTS,
             *non_conformance.CONTRACTS, *action.CONTRACTS]
TOOLS = (
    "save_inspection_template", "list_inspection_templates", "record_inspection", "record_verdict",
    "attach_certificate", "list_certificates", "remove_certificate", "list_inspections", "get_inspection",
    "raise_non_conformance", "plan_action", "complete_resolution", "resolve_non_conformance",
    "cancel_non_conformance", "list_non_conformances", "get_non_conformance", "list_actions", "get_action",
)
MANIFEST = Manifest(
    name=APP, version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-quality",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026", depends={}, conflicts=[],
    owned_tables=[table.name for table in TABLES], contracts={contract.name: contract.effect for contract in CONTRACTS},
    calls=[], slots={}, voucher_types=[], capabilities=Capabilities(network=[], files=[]), metrics=[],
    uses=["purchases.purchase_receipts?", "manufacturing.work_order?", "stock.goods_receipts?",
          "stock.lots_on_hand?", "stock.serials_on_hand?", "stock.list_warehouses?", "stock.stock_on_hand?",
          "sales.delivery?"],
    plugin_contract="plugin/6", tier="optional", planned_areas=["planned.quality"],
    series=["QI", "NC", "QA"], reports=[report.name for report in REPORTS], attachment_types=[ATTACHMENT_TYPE],
    name_columns=["quality_resolution.who"],
    areas=[AreaDecl(key=APP, words="quality inspections", place=160)],
    tool_areas={name: ToolPlace(area=APP, place=index * 10) for index, name in enumerate(TOOLS, 1)},
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=CONTRACTS, reports=REPORTS)
PLUGIN.title = "Quality"
PLUGIN.adds = ("Quality inspections, non-conformances and corrective actions. "
               "Records only: nothing posts and no stock moves.")
PLUGIN.sends = ""

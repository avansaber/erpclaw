"""Fixed assets app."""
from erpclaw_core.declarations import AreaDecl, DueWork, PostingType, ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from .contracts import CONTRACTS
from .reports import ASSET_FORECAST, ASSET_REGISTER
from .services import SERVICES
from .tables import TABLES

MANIFEST = Manifest(
    name="fixed_assets", version="0.0.2", publisher=PUBLISHER, distribution="erpclaw-fixed-assets",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0040", depends={}, conflicts=[],
    owned_tables=[table.name for table in TABLES], contracts={c.name: c.effect for c in CONTRACTS},
    calls=[], slots={}, voucher_types=["asset_depreciation", "asset_disposal"],
    capabilities=Capabilities(network=[], files=[]), metrics=[], reports=[ASSET_REGISTER.name, ASSET_FORECAST.name],
    plugin_contract="plugin/6", tier="optional", series=["FA"], planned_areas=["planned.assets"],
    uses=["core.preview_dimension_value?", "core.make_dimension_value?", "purchases.bill_asset_lines?",
          "chart.insert_accounts?", "*.voucher_numbers?", "budgets.spend_left?", "budgets.check_spend?",
          "transactions.line_moves?", "transactions.line_chain?", "sales.income_left?"],
    services=[ServiceDecl(name=s.name, effect=s.effect) for s in SERVICES],
    due_work=[DueWork(service="due_work")],
    posting_types={"asset_depreciation": PostingType(moves="protected", label="a depreciation line",
                   undo="reverse the depreciation line", undo_action="reverse_depreciation"),
                   "asset_disposal": PostingType(moves="protected", label="an asset disposal",
                   undo="reverse the disposal", undo_action="reverse_asset_disposal")},
    approval_amounts=["post_depreciation", "reverse_depreciation", "dispose_asset", "reverse_asset_disposal"],
    areas=[AreaDecl(key="fixed_assets", place=210,
                    words="asset categories, the asset register, depreciation, and selling or scrapping assets")],
    tool_areas={c.name: ToolPlace(area="fixed_assets", place=i * 10) for i, c in enumerate(CONTRACTS, 1)},
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=CONTRACTS, services=SERVICES,
                reports=[ASSET_REGISTER, ASSET_FORECAST])
PLUGIN.title = "Fixed assets app"
PLUGIN.adds = ("An asset register: categories with their accounts, and assets with cost, life and residual, "
               "their depreciation, and selling or scrapping them. Each asset is a tag on the books' lines.")
PLUGIN.sends = ""

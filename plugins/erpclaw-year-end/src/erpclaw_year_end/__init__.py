"""Year end plugin: the year-end checklist, locking periods, closing the year and opening the next."""
from erpclaw_core.declarations import AreaDecl, ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, Source
from erpclaw_core.plugins import Plugin

from .checklist import CONTRACT as CHECKLIST
from .close import CONTRACT as CLOSE
from .lock_periods import CONTRACT as LOCK_PERIODS
from .open_fiscal_year import CONTRACT as OPEN_FISCAL_YEAR

MANIFEST = Manifest(
    name="year_end", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-year-end",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026", depends={}, conflicts=[], owned_tables=[],
    contracts={"run_year_end_checklist": "read", "lock_periods": "write", "close_year": "write",
               "open_fiscal_year": "write"},
    calls=[],
    slots={}, voucher_types=[],
    capabilities=Capabilities(network=[], files=[]), metrics=[],
    # optional: the checklist and the close list the year's draft invoices, list the stock items and value them
    # through these, and say so when sales or stock is off
    uses=["sales.draft_invoices?", "stock.stock_items?", "stock.stock_on_hand?", "fixed_assets.due_lines?"],
    plugin_contract="plugin/6", tier="default",
    areas=[AreaDecl(key="year_end", words="year end, locked periods, the export for the tax preparer", place=110)],
    tool_areas={"close_year": ToolPlace(area="year_end", place=10),
                "lock_periods": ToolPlace(area="year_end", place=20),
                "open_fiscal_year": ToolPlace(area="year_end", place=30),
                "run_year_end_checklist": ToolPlace(area="year_end", place=40)},
    rights={"close_year": "close_period", "lock_periods": "close_period", "open_fiscal_year": "close_period"},
    approval_amounts=["close_year"],
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module",
                contracts=[CHECKLIST, LOCK_PERIODS, CLOSE, OPEN_FISCAL_YEAR], title="Year End",
                adds="Year-end checklist, locking periods, closing the year and opening the next fiscal year.", sends="")

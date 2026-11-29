"""Year end plugin: the year-end checklist, locking periods, closing the year and opening the next."""
from erpclaw_core.manifest import PUBLISHER, Capabilities, Events, Manifest, Source
from erpclaw_core.plugins import Plugin

from .checklist import CONTRACT as CHECKLIST
from .close import CONTRACT as CLOSE
from .lock_periods import CONTRACT as LOCK_PERIODS
from .open_fiscal_year import CONTRACT as OPEN_FISCAL_YEAR

MANIFEST = Manifest(
    name="year_end", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-year-end",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026", depends={"sales": ">=0.0.6"}, conflicts=[], owned_tables=[],
    contracts={"run_year_end_checklist": "read", "lock_periods": "write", "close_year": "write",
               "open_fiscal_year": "write"},
    calls=[],
    events=Events(emits=[], consumes=[]), slots={}, voucher_types=[],
    capabilities=Capabilities(network=[], files=[]), metrics=[],
    # optional: the checklist and the close value stock through it, and say so when stock is off
    uses=["stock.stock_on_hand?"],
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module",
                contracts=[CHECKLIST, LOCK_PERIODS, CLOSE, OPEN_FISCAL_YEAR], title="Year End",
                adds="Year-end checklist, locking periods, closing the year and opening the next fiscal year.", sends="")

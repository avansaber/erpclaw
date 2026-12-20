"""Currency plugin: dated exchange rates for foreign invoices and bills, and the revaluation of open balances."""
from erpclaw_core.declarations import OwedSource, PostingType, ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from . import tables as _tables  # noqa: F401  (registers the currency tables on the metadata)
from .rates import CONTRACT, SERVICES
from .revaluation import CONTRACT as REVALUE, REVERSAL_TYPE, RUN_TYPE
from .revaluation_report import REPORTS

# The run posts its own mirror on the first day of the next period (`revaluation.commit`), so nothing is undone by
# hand; the refusal frame reads "{voucher} is {label}; to fix it, {undo} and record it again."
_REVERSE = ("no action is needed: the run reverses itself on the first day of the next period, so there is no "
            "need to move it back")

MANIFEST = Manifest(
    name="currency", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-currency",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026", depends={}, conflicts=[],
    owned_tables=["currency_rate", "currency_revaluation_run", "currency_revaluation_line"],
    contracts={"set_exchange_rate": "write", "revalue_open_balances": "write"}, calls=[],
    slots={}, voucher_types=[RUN_TYPE, REVERSAL_TYPE],
    capabilities=Capabilities(network=[], files=[]), metrics=[],
    # lookup_rate returns the ID, spelling and date of the same stored rate.
    services=[ServiceDecl(name=s.name, effect=s.effect) for s in SERVICES],
    # optional: the reference rate on the rate card comes from the exchange rates plugin when it is on
    uses=["exchange_rates.reference_rate?"],
    plugin_contract="plugin/6", tier="default", series=["RV"],
    tool_areas={"set_exchange_rate": ToolPlace(area="ledger", place=60),
                "revalue_open_balances": ToolPlace(area="ledger", place=80)},
    posting_types={RUN_TYPE: PostingType(moves="protected", label="an exchange revaluation", undo=_REVERSE),
                   REVERSAL_TYPE: PostingType(moves="protected", label="an exchange revaluation reversal",
                                              undo=_REVERSE)},
    rights={"revalue_open_balances": "close_period"},
    approval_amounts=["revalue_open_balances"],
    owed_sources=[OwedSource(RUN_TYPE, "receivable"), OwedSource(REVERSAL_TYPE, "receivable"),
                  OwedSource(RUN_TYPE, "payable"), OwedSource(REVERSAL_TYPE, "payable")],
    reports=["exchange_revaluation"],
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=[CONTRACT, REVALUE], services=SERVICES,
                reports=REPORTS, title="Currency", adds="Exchange rates for foreign invoices and bills.",
                sends="")

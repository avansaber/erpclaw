"""Bank plugin: bank accounts, statements and reconciliation."""
from erpclaw_core.contracts import Service
from erpclaw_core.declarations import AreaDecl, ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, Source
from erpclaw_core.module_registry import join_modules
from erpclaw_core.plugins import Plugin

from . import tables as _tables  # noqa: F401  (registers the bank tables)
from .bank_accounts import CONTRACT
from .default_account import DefaultAccountIn, DefaultAccountOut, default_account as run_default_account
from .feed_lines import SERVICES as FEED_LINE_SERVICES
from .reconcile import EXPLAIN_DIFFERENCE_CONTRACT, RECONCILE_ACCOUNT_CONTRACT
from .statements import IMPORT_STATEMENT_CONTRACT, LIST_STATEMENTS_CONTRACT
from .unlink import UNLINK_VOUCHER


# A new action arrives as a new module beside these, with its CONTRACTS,
# SERVICES and DECLARES (any of tool_areas, uses, approval_amounts, rights);
# this file stays unchanged. The core's module join collects them; the names
# below are the ones this file registers itself, so the join leaves them out.
_OWN_CONTRACTS = [CONTRACT, IMPORT_STATEMENT_CONTRACT, LIST_STATEMENTS_CONTRACT,
                  RECONCILE_ACCOUNT_CONTRACT, EXPLAIN_DIFFERENCE_CONTRACT]
_OWN_SERVICES = [
    Service("default_account", "read", DefaultAccountIn, DefaultAccountOut, run_default_account),
    UNLINK_VOUCHER,
    *FEED_LINE_SERVICES,
]
_OWN_DECLARES: dict = {
    "tool_areas": {"add_bank_account": ToolPlace(area="bank", place=10),
                   "import_statement": ToolPlace(area="bank", place=30),
                   "list_statements": ToolPlace(area="bank", place=40),
                   "reconcile_account": ToolPlace(area="bank", place=50),
                   "explain_difference": ToolPlace(area="bank", place=60)},
    "uses": ["*.voucher_numbers?"],
    "approval_amounts": [],
    "rights": {},
}

_JOINED = join_modules(
    "erpclaw_bank",
    registered=frozenset([c.name for c in _OWN_CONTRACTS] + [s.name for s in _OWN_SERVICES]),
)


def _declared(key: str):
    """This file's entries of one declaration key with the joined modules' ones.

    A contract's entry (its tool area, right or approval amount) given twice
    is an import error. A service two modules use is listed once.
    """
    own, joined = _OWN_DECLARES[key], _JOINED.declares.get(key)
    if joined is None:
        return own
    if isinstance(own, dict) and isinstance(joined, dict):
        twice = sorted(set(own) & set(joined))
        if twice:
            raise ImportError(f"erpclaw_bank: {key} entry {twice[0]!r} is given twice")
        return {**own, **joined}
    if isinstance(own, list) and isinstance(joined, list):
        entries = [*own, *joined]
        if key == "uses":
            return list(dict.fromkeys(entries))
        twice = sorted({e for e in entries if entries.count(e) > 1})
        if twice:
            raise ImportError(f"erpclaw_bank: {key} entry {twice[0]!r} is given twice")
        return entries
    raise ImportError(f"erpclaw_bank: a module gives {key} in the wrong shape")


_UNKNOWN = sorted(set(_JOINED.declares) - set(_OWN_DECLARES))
if _UNKNOWN:
    raise ImportError(f"erpclaw_bank: a module declares the unknown key {_UNKNOWN[0]!r}")

_CONTRACTS = [*_OWN_CONTRACTS, *_JOINED.contracts]
SERVICES = [*_OWN_SERVICES, *_JOINED.services]

MANIFEST = Manifest(
    name="bank", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-bank",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0001", depends={}, conflicts=[],
    owned_tables=["bank_account_detail", "bank_statement", "bank_statement_line",
                  "bank_line_link", "bank_reconcile_run", "bank_rule", "bank_old_item",
                  "bank_set_against"],
    contracts={c.name: c.effect for c in _CONTRACTS}, calls=[],
    slots={}, voucher_types=[],
    capabilities=Capabilities(network=[], files=[]), metrics=[],
    services=[ServiceDecl(name=s.name, effect=s.effect) for s in SERVICES],
    plugin_contract="plugin/6", tier="default",
    areas=[AreaDecl(key="bank", words="bank and cash accounts, statements, reconciling, transfers", place=80)],
    tool_areas=_declared("tool_areas"),
    uses=_declared("uses"),
    approval_amounts=_declared("approval_amounts"),
    rights=_declared("rights"),
    name_columns=["bank_account_detail.bank_name"],
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module",
    contracts=_CONTRACTS, title="Bank",
    adds="Adding bank accounts, importing statements, and reconciling them.",
    services=SERVICES)

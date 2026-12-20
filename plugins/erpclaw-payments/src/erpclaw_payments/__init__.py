"""The payments plugin: pay links on invoices, the settings and poll state behind them, and the card provider's
sessions, refunds, disputes, payouts and balance as staged findings."""
from __future__ import annotations

from erpclaw_core.declarations import AreaDecl
from erpclaw_core.manifest import PUBLISHER, Capabilities, Events, Manifest, ServiceDecl, Source
from erpclaw_core.module_registry import join_modules
from erpclaw_core.plugins import Plugin

from . import tables as _tables  # noqa: F401  (registers the payments tables)

OWNED_TABLES = ["pay_setting", "pay_link", "pay_provider_state", "pay_finding"]
STATE_TABLES = ["pay_link", "pay_provider_state", "pay_finding"]
NETWORK_HOSTS = ["api.stripe.com", "api-m.paypal.com", "api-m.sandbox.paypal.com"]
KEY_NAMES = ["stripe_restricted_key", "paypal_client_id", "paypal_client_secret"]
AREAS = [AreaDecl(key="payments", place=84, words=(
    "online payments: pay links on invoices, the payments, refunds, disputes and payouts of Stripe, "
    "and the payments of PayPal"))]
TITLE = "Online payments"
ADDS = "Pay links on invoices, paid by card through your own Stripe or PayPal account."
SENDS = ("To your own Stripe or PayPal account: the invoice number, the amount and the currency; "
         "for PayPal also the customer's name and email.")

_JOINED = join_modules("erpclaw_payments", parts=("CONTRACTS", "SERVICES", "SLOT_FILLERS"))
CONTRACTS = list(_JOINED.contracts)
SERVICES = list(_JOINED.services)
SLOT_FILLERS: dict = {}
for _slot, _fn in _JOINED.parts["SLOT_FILLERS"]:
    if _slot in SLOT_FILLERS:
        raise ImportError(f"slot {_slot} is filled twice")
    SLOT_FILLERS[_slot] = _fn
# The modules' DECLARES, key by key; each key is a manifest field (tool_areas, uses, slots, poll, ...).
JOINED = dict(_JOINED.declares)

_kwargs: dict = dict(
    name="payments", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-payments",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0040", depends={"sales": ">=0.0.1", "chart": ">=0.0.1"}, conflicts=[],
    owned_tables=list(OWNED_TABLES), contracts={c.name: c.effect for c in CONTRACTS}, calls=[],
    events=Events(emits=[], consumes=[]), slots={}, voucher_types=[],
    capabilities=Capabilities(network=list(NETWORK_HOSTS), files=[]), metrics=[],
    services=[ServiceDecl(name=s.name, effect=s.effect) for s in SERVICES], uses=[],
    planned_areas=["planned.connector.stripe"],
    plugin_contract="plugin/6", tier="optional", areas=list(AREAS),
)
# The key names and the state tables are manifest fields of the connector contract; they are declared once the
# core's manifest has them.
if "key_names" in Manifest.model_fields:
    _kwargs["key_names"] = list(KEY_NAMES)
if "state_tables" in Manifest.model_fields:
    _kwargs["state_tables"] = list(STATE_TABLES)
_kwargs.update(JOINED)
_kwargs["uses"] = [*_kwargs["uses"], "budgets.spend_left?", "budgets.check_spend?"]

MANIFEST = Manifest(**_kwargs)
PLUGIN = Plugin(manifest=MANIFEST, kind="connector", contracts=list(CONTRACTS), services=list(SERVICES),
                slots=dict(SLOT_FILLERS), title=TITLE, adds=ADDS, sends=SENDS)

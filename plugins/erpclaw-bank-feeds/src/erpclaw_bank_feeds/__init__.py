"""The bank feeds plugin: three tables (the connection, the account map, the staged lines), the manifest and the plugin."""
from __future__ import annotations

from erpclaw_core.declarations import AreaDecl
from erpclaw_core.manifest import PUBLISHER, Capabilities, Events, Manifest, ServiceDecl, Source
from erpclaw_core.module_registry import join_modules
from erpclaw_core.plugins import Plugin

from . import tables as _tables  # noqa: F401  (registers the feed tables)

# The tables the fetch writes, and the only ones it may: staged rows are not
# books, and each entry into the books is a card of its own.
STATE_TABLES = ("feed_connection", "feed_account_map", "feed_staged_line")

_JOINED = join_modules("erpclaw_bank_feeds")
CONTRACTS = _JOINED.contracts
SERVICES = _JOINED.services
DECLARED = _JOINED.declares

MANIFEST = Manifest(
    name="bank_feeds", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-bank-feeds",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0001",
    depends={"bank": ">=0.0.1"}, conflicts=[],
    owned_tables=["feed_connection", "feed_account_map", "feed_staged_line"],
    contracts={c.name: c.effect for c in CONTRACTS}, calls=[],
    events=Events(emits=[], consumes=[]), slots={}, voucher_types=[],
    capabilities=Capabilities(network=["bridge.simplefin.org", "beta-bridge.simplefin.org"], files=[]),
    metrics=[],
    services=[ServiceDecl(name=s.name, effect=s.effect) for s in SERVICES],
    uses=list(DECLARED.get("uses", [])),
    planned_areas=["planned.connector.bank_statements"],
    plugin_contract="plugin/6",
    areas=[AreaDecl(key="bank_feeds", words="bank lines from your bank through SimpleFIN, without a file",
                    place=86)],
    tool_areas=dict(DECLARED.get("tool_areas", {})),
    rights=dict(DECLARED.get("rights", {})),
    key_names=["simplefin_access_url"],
    due_work=list(DECLARED.get("due_work", [])),
    poll=DECLARED.get("poll"),
    state_tables=list(STATE_TABLES),
)
PLUGIN = Plugin(manifest=MANIFEST, kind="connector", contracts=CONTRACTS, title="Bank feeds",
    adds="Bank lines from your own SimpleFIN Bridge account, without a file.",
    sends="Nothing from your books: the request asks SimpleFIN for your accounts' lines.",
    services=SERVICES)

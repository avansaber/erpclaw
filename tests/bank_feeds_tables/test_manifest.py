"""The manifest declares the three tables; the loader accepts the plugin."""
from __future__ import annotations

from importlib import metadata as import_metadata

import erpclaw_bank_feeds as feeds
from erpclaw_core.declarations import AreaDecl, DueWork, Poll, ToolPlace
from erpclaw_core.manifest import PUBLISHER, ServiceDecl
from erpclaw_core.migrate import core_revisions
from erpclaw_core.plugins import REGISTRY, load_plugins

from feeds_support import TABLES

# The bind, key test, line list, fetch and import modules, in module name order: two writes and three reads,
# their places, the import's uses of the bank's feed seam, the line list's due work service and the fetch's poll.
CONTRACTS = {"bind_feed_account": "write", "test_bank_feed_key": "read", "list_feed_lines": "read",
             "fetch_bank_lines": "read", "import_feed_lines": "write"}
TOOL_AREAS = {"bind_feed_account": ToolPlace(area="bank_feeds", place=20),
              "test_bank_feed_key": ToolPlace(area="bank_feeds", place=720),
              "list_feed_lines": ToolPlace(area="bank_feeds", place=710),
              "fetch_bank_lines": ToolPlace(area="bank_feeds", place=700),
              "import_feed_lines": ToolPlace(area="bank_feeds", place=30)}
USES = ["bank.preview_fed_lines", "bank.take_fed_lines"]
DUE_WORK = [DueWork(service="due_work", batches=[])]
POLL = Poll(read="fetch_bank_lines", calls=1, seconds=60)


def test_the_entry_point_registers_the_plugin():
    entries = [ep for ep in import_metadata.entry_points(group="erpclaw.plugins") if ep.name == "bank_feeds"]
    assert len(entries) == 1
    assert entries[0].load().manifest.name == "bank_feeds"


def test_manifest_declares_the_tables_and_names_bank():
    manifest = feeds.MANIFEST
    assert (manifest.name, manifest.version) == ("bank_feeds", "0.0.1")
    assert (manifest.publisher, manifest.distribution, manifest.licence) == (
        PUBLISHER, "erpclaw-bank-feeds", "GPL-3.0-only")
    assert manifest.engine == ">=0.0.2"
    assert manifest.after_core_revision in core_revisions()
    assert manifest.depends == {"bank": ">=0.0.1"}
    assert manifest.conflicts == []
    assert manifest.owned_tables == list(TABLES)
    assert manifest.contracts == CONTRACTS and manifest.calls == []
    assert manifest.slots == {} and manifest.voucher_types == []
    assert manifest.capabilities.network == ["bridge.simplefin.org", "beta-bridge.simplefin.org"]
    assert manifest.capabilities.files == [] and manifest.metrics == []
    assert manifest.services == [ServiceDecl(name="due_work", effect="read")] and manifest.uses == USES
    assert manifest.key_names == ["simplefin_access_url"]
    assert manifest.state_tables == list(TABLES)
    assert manifest.plugin_contract == "plugin/5"
    assert manifest.areas == [AreaDecl(key="bank_feeds",
                                       words="bank lines from your bank through SimpleFIN, without a file",
                                       place=86)]
    assert manifest.tool_areas == TOOL_AREAS and manifest.rights == {}
    assert manifest.due_work == DUE_WORK and manifest.poll == POLL


def test_state_tables_are_the_owned_tables():
    assert feeds.STATE_TABLES == tuple(feeds.MANIFEST.owned_tables) == TABLES
    assert tuple(feeds.MANIFEST.state_tables) == TABLES


def test_plugin_shape():
    assert feeds.PLUGIN.kind == "connector"
    assert feeds.PLUGIN.title == "Bank feeds"
    assert feeds.PLUGIN.adds == "Bank lines from your own SimpleFIN Bridge account, without a file."
    assert feeds.PLUGIN.sends == "Nothing from your books: the request asks SimpleFIN for your accounts' lines."
    assert [c.name for c in feeds.PLUGIN.contracts] == list(CONTRACTS)
    assert [s.name for s in feeds.PLUGIN.services] == ["due_work"]


def test_the_modules_declare_the_reads_the_due_work_and_the_poll():
    assert {c.name: c.effect for c in feeds.CONTRACTS} == CONTRACTS
    assert [(s.name, s.effect) for s in feeds.SERVICES] == [("due_work", "read")]
    assert feeds.DECLARED == {"tool_areas": TOOL_AREAS, "uses": USES, "due_work": DUE_WORK, "poll": POLL}


def test_digest_is_stable():
    first, second = feeds.MANIFEST.digest(), feeds.MANIFEST.digest()
    assert first == second and len(first) == 64


def test_loader_registers_the_plugin_after_bank():
    load_plugins()
    assert REGISTRY.plugins["bank_feeds"] is feeds.PLUGIN
    assert REGISTRY.order.index("bank_feeds") > REGISTRY.order.index("bank")
    assert REGISTRY.plugins["bank_feeds"].manifest.owned_tables == list(TABLES)

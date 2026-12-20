"""A connector reaches its manifest hosts always, and the one host a person named for it only in the books that
store that host; the key goes in the header the connector declares.

The planted shop connector allows a person-named host; its install row in the demo books stores `shop.example`.
A second planted connector stores its own host. Every call runs inside `outside.for_books` on the books it reads.
"""
from __future__ import annotations

import base64
import hashlib
import json

import pytest
from sqlalchemy import MetaData, create_engine, update
from sqlalchemy.pool import NullPool

import call_helpers as th
import service_plugins as sp

from erpclaw_core import common, db, outside
from erpclaw_core import models as m
from erpclaw_core.common import Refusal
from erpclaw_core.connector_call import call
from erpclaw_core.manifest import _DIGEST_DEFAULTS, DIGEST_OPTIONAL, Capabilities, Manifest
from erpclaw_core.plugins import REGISTRY, Plugin, PluginRefused, load_plugins
from conftest import empty_books

from erpclaw_core.db import create_all


SHOP, OTHER = "shopprobe", "othershopprobe"
MANIFEST_HOST = "api.shopprobe.example"
STORED, OTHER_STORED = "shop.example", "othershop.example"
KEY = "shop_key"
VALUE = th.made_up("shop")


def _connector(name: str, *, hosts=(MANIFEST_HOST,), keys=(KEY,), **fields) -> Plugin:
    return Plugin(manifest=sp.manifest(name, capabilities=Capabilities(network=list(hosts), files=[]),
                                       key_names=list(keys), **fields),
                  kind="connector", title=name, artifact_digest="0" * 64)


def _store_host(engine, name: str, host: str | None) -> None:
    with engine.begin() as conn:
        conn.execute(update(m.plugin_install).where(m.plugin_install.c.name == name).values(person_host=host))


@pytest.fixture
def shop(engine, monkeypatch):
    """The demo books with the two shop connectors switched on, each storing its own host, and the shop's key."""
    sp.install(monkeypatch, engine, _connector(SHOP, person_host=True),
               _connector(OTHER, hosts=("api.othershop.example",), keys=("other_key",), person_host=True))
    _store_host(engine, SHOP, STORED)
    _store_host(engine, OTHER, OTHER_STORED)
    th.plant_keys(monkeypatch, {(SHOP, KEY): VALUE, (OTHER, "other_key"): th.made_up("other")})
    return engine


def _in_books(engine, make):
    with engine.connect() as conn:
        with outside.for_books(conn):
            return make()


def test_person_host_reached(shop, monkeypatch):
    """Test 5: the stored host is in no manifest and is reached; the answer carries it."""
    sent = th.fake_transport(monkeypatch, lambda req: (200, b'{"orders": []}'))
    answer = _in_books(shop, lambda: call(SHOP, KEY, "GET", f"https://{STORED}/v1/orders"))
    assert (answer.status, answer.host, answer.data) == (200, STORED, {"orders": []})
    (request,) = sent
    assert request.url == f"https://{STORED}/v1/orders"
    assert dict(request.headers)["Authorization"] == f"Bearer {VALUE}"
    # Outside these books' block only the manifest hosts pass.
    with pytest.raises(Refusal) as got:
        call(SHOP, KEY, "GET", f"https://{STORED}/v1/orders")
    assert got.value.code == "host_not_allowed"
    assert len(sent) == 1


@pytest.fixture
def other_books(other_database):
    """A second set of books holding only what the door reads: the owner mark and the shop's install row, switched
    on and storing no host."""
    eng = create_engine(other_database, poolclass=NullPool)
    tables = MetaData()
    for table in (db.owner, m.plugin_install):
        table.to_metadata(tables)
    tables.create_all(eng)
    load_plugins()
    with eng.begin() as conn:
        conn.execute(tables.tables[db.owner.name].insert().values(mark=db.DEMO_MARK))
        conn.execute(tables.tables["plugin_install"].insert().values(
            name=SHOP, version="1.0.0", kind="connector", installed_at=common.now(), manifest_digest="0" * 64,
            artifact_digest="0" * 64, after_core_revision="0004", status="installed", person_host=None))
    try:
        yield eng
    finally:
        eng.dispose()


def test_other_host_refused(shop, other_books, monkeypatch):
    """Test 6: another host, a host below the stored one, the stored host of another app and the stored host read
    in another books are each refused `host_not_allowed`, and nothing is sent."""
    sent = th.fake_transport(monkeypatch, lambda req: (200, b'{"orders": []}'))
    for url in ("https://other.example/v1/orders", f"https://api.{STORED}/v1/orders",
                f"https://{OTHER_STORED}/v1/orders", f"http://{STORED}/v1/orders",
                f"https://{STORED}:8443/v1/orders", th.access_url(STORED, "user", th.made_up("shop"), "/v1/orders")):
        with pytest.raises(Refusal) as got:
            _in_books(shop, lambda: call(SHOP, KEY, "GET", url))
        assert got.value.code == "host_not_allowed"
        assert got.value.message.endswith(f" is not allowed for app '{SHOP}'.")
    with pytest.raises(Refusal) as got:
        _in_books(other_books, lambda: call(SHOP, KEY, "GET", f"https://{STORED}/v1/orders"))
    assert got.value.code == "host_not_allowed"
    assert got.value.message == f"Host '{STORED}' is not allowed for app '{SHOP}'."
    # A switched-off app's stored host is not read: only enabled apps keep theirs.
    with shop.begin() as conn:
        conn.execute(update(m.plugin_install).where(m.plugin_install.c.name == SHOP).values(status="disabled"))
    with pytest.raises(Refusal) as got:
        _in_books(shop, lambda: call(SHOP, KEY, "GET", f"https://{STORED}/v1/orders"))
    assert got.value.code == "host_not_allowed"
    assert sent == []


def test_manifest_host_still_works(engine, monkeypatch):
    """Test 7 (guard): a manifest host is reached with no stored host, inside the books and outside them."""
    sp.install(monkeypatch, engine, _connector(SHOP))
    th.plant_keys(monkeypatch, {(SHOP, KEY): VALUE})
    sent = th.fake_transport(monkeypatch, lambda req: (200, b'{"ok": true}'))
    url = f"https://{MANIFEST_HOST}/v1/orders"
    assert _in_books(engine, lambda: call(SHOP, KEY, "GET", url)).host == MANIFEST_HOST
    assert call(SHOP, KEY, "POST", url, form=[("a", "b")]).host == MANIFEST_HOST
    assert [req.url for req in sent] == [url, url]
    assert {dict(req.headers)["Authorization"] for req in sent} == {f"Bearer {VALUE}"}


def test_person_host_replay(shop, tmp_path, monkeypatch):
    """Test 8: a recorded reply in the stored host's folder answers on marked books and the per-books count moves;
    an access-address call with no key finds the stored host's folder too."""
    replay = tmp_path / "replay"
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(replay))
    th.write_reply(replay, STORED, "GET-v1-orders-n1.json", {"orders": ["first"]})
    th.write_reply(replay, STORED, "GET-v1-orders-n2.json", {"orders": ["second"]})
    sent = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    first = _in_books(shop, lambda: call(SHOP, KEY, "GET", f"https://{STORED}/v1/orders"))
    second = _in_books(shop, lambda: call(SHOP, KEY, "GET", f"https://{STORED}/v1/orders"))
    assert (first.host, first.data, second.data) == (STORED, {"orders": ["first"]}, {"orders": ["second"]})
    feeds = _connector("feedshopprobe", hosts=("bridge.feedshop.example",), keys=("access_url",), person_host=True)
    sp.install(monkeypatch, shop, feeds)
    _store_host(shop, "feedshopprobe", "feeds.shop.example")
    th.write_reply(replay, "feeds.shop.example", "GET-accounts-n1.json", {"accounts": []})
    answer = _in_books(shop, lambda: call("feedshopprobe", "access_url", "GET", "accounts", auth="address"))
    assert (answer.host, answer.data) == ("feeds.shop.example", {"accounts": []})
    assert sent == []


def test_declared_header_name(monkeypatch):
    """Test 9: a connector declaring `X-Shop-Key` sends the key under that name and no `Authorization`; with no
    declaration the key goes in `Authorization` as today. The load refuses a header name that is not one plain
    token or that the request itself sets, a person host on anything but a connector, and a keyed connector that
    can reach no host."""
    th.register(monkeypatch, _connector(SHOP, keys=(KEY, "access_url"), key_header="X-Shop-Key"),
                th.connector("plainprobe", ["api.plain.example"], ["plain_key"], "Probe plain"))
    password = th.made_up("shop", "address")
    bearer_key = th.made_up("default", "header")
    access_url = th.access_url(MANIFEST_HOST, "user", password, "/v1")
    th.plant_keys(monkeypatch, {(SHOP, KEY): VALUE, (SHOP, "access_url"): access_url,
                               ("plainprobe", "plain_key"): bearer_key})
    th.clear_tokens()
    sent = th.fake_transport(monkeypatch, lambda req: (200, b'{"ok": true}'))
    call(SHOP, KEY, "GET", f"https://{MANIFEST_HOST}/v1/orders")
    call("plainprobe", "plain_key", "GET", "https://api.plain.example/v1/orders")
    call(SHOP, "access_url", "GET", "orders", auth="address")
    shop_headers, plain_headers, address_headers = (dict(req.headers) for req in sent)
    assert shop_headers["X-Shop-Key"] == VALUE
    assert "Authorization" not in shop_headers
    assert plain_headers["Authorization"] == f"Bearer {bearer_key}"
    assert "X-Shop-Key" not in plain_headers
    assert address_headers["Authorization"] == "Basic " + base64.b64encode(f"user:{password}".encode("ascii")).decode("ascii")
    assert "X-Shop-Key" not in address_headers
    assert sent[-1].url == f"https://{MANIFEST_HOST}/v1/orders"
    for header in ("Host", "content-length", "Content-Type", "Cookie", "Transfer-Encoding", "X Shop", "X-Shop:",
                   ""):
        with pytest.raises(PluginRefused) as got:
            th.register(monkeypatch, _connector("badheaderprobe", key_header=header))
        assert "key header" in str(got.value)
    with pytest.raises(PluginRefused) as got:
        th.register(monkeypatch, Plugin(manifest=sp.manifest("hostmoduleprobe", person_host=True),
                                        kind="business-module", artifact_digest="0" * 64))
    assert "person host" in str(got.value)
    with pytest.raises(PluginRefused):
        th.register(monkeypatch, _connector("nohostprobe", hosts=()))
    th.register(monkeypatch, _connector("ownhostprobe", hosts=(), person_host=True))


def _digest_without(manifest: Manifest, *fields: str) -> str:
    """The manifest's digest computed by hand: the optional fields at their default left out, and `fields` too."""
    body = manifest.model_dump(mode="json")
    for key in DIGEST_OPTIONAL:
        if key in body and (not body[key] or body[key] == _DIGEST_DEFAULTS.get(key)):
            del body[key]
    for key in fields:
        body.pop(key, None)
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def test_old_manifest_keeps_its_digest():
    """Test 10 (guard): a manifest with neither new field loads, and its digest, and that of each loaded app using
    neither, equals the digest without the fields, so books set up before them keep their recorded digest. An app
    that uses one has it in its digest."""
    load_plugins()
    planted = sp.manifest("digestprobe", key_names=["probe_key"],
                          capabilities=Capabilities(network=["api.digest.example"], files=[]))
    assert planted.digest() == _digest_without(planted, "key_header", "person_host")
    using = set()
    for name in REGISTRY.order:
        manifest = REGISTRY.plugins[name].manifest
        if manifest.key_header == "Authorization" and not manifest.person_host:
            assert manifest.digest() == _digest_without(manifest, "key_header", "person_host"), name
        else:
            using.add(name)
            assert manifest.digest() == _digest_without(manifest), name
    assert using == {"shop_link"}

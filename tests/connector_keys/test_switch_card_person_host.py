"""The switch-on card takes the host a person names for a shop connector: shown, stored per books, replaceable,
and refused when it cannot be used or when the app takes no host. Books from before the stored host update and
open, and a start on them refuses in today's words.
"""
from __future__ import annotations

import json

import pytest
from alembic import command
from sqlalchemy import inspect, select, update
from sqlalchemy.engine import make_url

from erpclaw_books_server import app as app_mod
from erpclaw_books_server.settings import StartupRefused
from erpclaw_core import books_update, connector_call, connector_keys, door, outside, plugins
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.connector_call import call
from erpclaw_core.migrate import applied_revisions, config, core_head
from erpclaw_core.plugin_switch import (SwitchOnPlugin, commit_switch_on, preview_switch_on, run_list_plugins,
                                        ListPlugins)
from erpclaw_core.plugins import check_installed, disable_plugin, record_disabled
from erpclaw_core.secrets import SecretValue

from keys_support import clean_books_env, make_connector, plant

SHOP = "shop_app"
SHOP_HOST = "api.shop-app.example"
KEY = "shop_key"
UNUSABLE = "That host cannot be used. Name the shop host, for example shop.example.com."
NO_KEYS_CARD = [("Adds", "Rates from the web."),
                ("Connects to", "rates.example.com"),
                ("What is sent", "Two currency codes."),
                ("From", "AvanSaber Inc 0.0.1"),
                ("Your books", "Nothing that is already there changes.")]


def _host_words(host: str) -> str:
    return f"{host}, the host you named. The app's key is sent there."


@pytest.fixture(autouse=True)
def _clean_keys():
    connector_keys.clear()
    yield
    connector_keys.clear()


def _shop_connector(*, person_host: bool = True):
    shop = make_connector(SHOP, "Your shop", [KEY], [SHOP_HOST], distribution="erpclaw-payments",
                          adds="Orders from your own shop.", sends="Invoice numbers and amounts.")
    object.__setattr__(shop.manifest, "person_host", person_host)
    return shop


@pytest.fixture
def books(engine, monkeypatch):
    """The demo books with a shop connector that takes a person-named host and a connector without keys, both
    recorded switched off."""
    no_keys = make_connector("no_keys", "No keys", [], ["rates.example.com"], distribution="erpclaw-payments",
                             adds="Rates from the web.", sends="Two currency codes.")
    registry = plant(monkeypatch, _shop_connector(), no_keys)
    with engine.begin() as conn:
        for name in (SHOP, "no_keys"):
            record_disabled(conn, registry.plugins[name])
    return engine


def _preview(engine, plugin: str, host: str | None = None):
    fields = {"plugin": plugin} if host is None else {"plugin": plugin, "host": host}
    with engine.connect() as conn:
        return preview_switch_on(company_ctx(conn), SwitchOnPlugin(**fields))


def _lines(engine, plugin: str, host: str | None = None) -> list:
    return [tuple(line) for line in _preview(engine, plugin, host).card.lines]


def _line(lines, label: str) -> str:
    return next(text for name, text in lines if name == label)


def _row(engine, name: str) -> dict:
    with engine.connect() as conn:
        return dict(conn.execute(select(m.plugin_install).where(m.plugin_install.c.name == name)).mappings().one())


def _switch_on(engine, fields: dict) -> dict:
    owner = door.person(engine)
    card = door.act(engine, "switch_on_plugin", fields, owner)
    assert card["kind"] == "card", card
    return door.approve(engine, card["card_id"], card["digest"], owner)


def _listed(engine, name: str) -> dict:
    with engine.connect() as conn:
        rows = run_list_plugins(company_ctx(conn), ListPlugins()).data["rows"]
    return next(row for row in rows if row["name"] == name)


def test_card_shows_and_stores_the_host(books):
    """Test 11: the preview shows the Host row with the entered host; the commit stores it with the audit row; a
    later card shows the stored host, a new one replaces it; the app list names it under Connects to."""
    lines = _lines(books, SHOP, "shop.example")
    assert _line(lines, "Connects to") == f"{SHOP_HOST}, shop.example"
    assert _line(lines, "Host") == _host_words("shop.example")
    labels = [name for name, _ in lines]
    assert labels.index("Host") == labels.index("Connects to") + 1
    done = _switch_on(books, {"plugin": SHOP, "host": "shop.example"})
    assert done["kind"] == "posted", done
    row = _row(books, SHOP)
    assert (row["status"], row["person_host"]) == ("installed", "shop.example")
    with books.connect() as conn:
        detail = conn.execute(select(m.audit_log.c.detail).where(
            m.audit_log.c.action == "switch_on_plugin", m.audit_log.c.document_id == SHOP)).scalar_one()
    assert json.loads(detail) == {"status": "on", "host": "shop.example"}
    assert _listed(books, SHOP)["connects_to"] == [SHOP_HOST, "shop.example"]
    with books.begin() as conn:
        disable_plugin(conn, SHOP)
    lines = _lines(books, SHOP)
    assert _line(lines, "Host") == _host_words("shop.example")
    assert _line(lines, "Connects to") == f"{SHOP_HOST}, shop.example"
    assert _switch_on(books, {"plugin": SHOP})["kind"] == "posted"
    assert _row(books, SHOP)["person_host"] == "shop.example"
    with books.begin() as conn:
        disable_plugin(conn, SHOP)
    assert _line(_lines(books, SHOP, "new-shop.example"), "Host") == _host_words("new-shop.example")
    assert _switch_on(books, {"plugin": SHOP, "host": "new-shop.example"})["kind"] == "posted"
    assert _row(books, SHOP)["person_host"] == "new-shop.example"
    assert _listed(books, SHOP)["connects_to"] == [SHOP_HOST, "new-shop.example"]


def test_an_app_that_is_on_takes_a_host_by_switching_off_and_on_again(books):
    """An app that is on gets no switch-on card; switched off by its card, its switch-on card takes the host."""
    with books.begin() as conn:
        conn.execute(update(m.plugin_install).where(m.plugin_install.c.name == SHOP).values(status="installed"))
    owner = door.person(books)
    on = door.act(books, "switch_on_plugin", {"plugin": SHOP, "host": "shop.example"}, owner)
    assert (on["kind"], on["code"]) == ("refusal", "plugin_already_on"), on
    off = door.act(books, "switch_off_plugin", {"plugin": SHOP}, owner)
    assert off["kind"] == "card", off
    assert door.approve(books, off["card_id"], off["digest"], owner)["kind"] == "posted"
    assert _switch_on(books, {"plugin": SHOP, "host": "shop.example"})["kind"] == "posted"
    row = _row(books, SHOP)
    assert (row["status"], row["person_host"]) == ("installed", "shop.example")


BAD_HOSTS = ["http://shop.example", "shop.example:8443", "user@shop.example", "shop.example/orders",
             "Shop.example", "shop", "192.168.1.20", "0x7f.1", "localhost", "shop.localhost", "shop.example.",
             ".shop.example", "shop..example", "shop_one.example", "shöp.example", "shop example",
             "a" * 250 + ".com", ""]


def test_bad_hosts_refused_on_the_card(books):
    """Test 12: an address, a port, a user name, a path, upper case, no dot, a number address, the local host, a dot
    at the end, an empty part and a name over 253 characters are each refused on the preview with its words, and
    nothing is stored. A shop card with no host and none stored is refused the same way."""
    assert len(BAD_HOSTS[-2]) == 254
    for host in BAD_HOSTS + [None]:
        with pytest.raises(Refusal) as got:
            _preview(books, SHOP, host)
        assert (got.value.code, got.value.message, got.value.data.get("field")) == (
            "host_not_usable", UNUSABLE, "host"), host
    refused = door.act(books, "switch_on_plugin", {"plugin": SHOP, "host": "shop.example:8443"}, door.person(books))
    assert (refused["kind"], refused["code"], refused["field"]) == ("refusal", "host_not_usable", "host"), refused
    assert _row(books, SHOP)["person_host"] is None
    assert _row(books, SHOP)["status"] == "disabled"


def test_plain_app_card_unchanged(books):
    """Test 13 (guard): an app that takes no host shows no Host row and needs no host field, as its card reads
    today."""
    assert _lines(books, "no_keys") == NO_KEYS_CARD


def test_host_for_a_plain_app_refused(books):
    """Test 14: a host sent for an app that takes none is refused on the preview and at the commit, and nothing is
    stored."""
    with pytest.raises(Refusal) as got:
        _preview(books, "no_keys", "shop.example")
    assert (got.value.code, got.value.data.get("field")) == ("host_not_for_app", "host")
    with books.connect() as conn:
        with conn.begin():
            with pytest.raises(Refusal) as got:
                commit_switch_on(company_ctx(conn), SwitchOnPlugin(plugin="no_keys", host="shop.example"), "probe")
    assert got.value.code == "host_not_for_app"
    row = _row(books, "no_keys")
    assert (row["status"], row["person_host"]) == ("disabled", None)


def test_a_stored_host_without_the_flag_is_ignored(books, monkeypatch):
    """Test 15: the host rule reads the manifest flag at each call: with it, the stored host is reached; without it,
    only the manifest host passes."""
    assert _switch_on(books, {"plugin": SHOP, "host": "shop.example"})["kind"] == "posted"
    connector_keys.install({(SHOP, KEY): SecretValue("shop")})
    sent = []
    monkeypatch.setattr(connector_call, "_send_keyed", lambda req: sent.append(req) or (200, b'{"ok": true}'))
    manifest = plugins.REGISTRY.plugins[SHOP].manifest
    with books.connect() as conn:
        with outside.for_books(conn):
            assert call(SHOP, KEY, "GET", "https://shop.example/v1/orders").host == "shop.example"
            object.__setattr__(manifest, "person_host", False)
            with pytest.raises(Refusal) as got:
                call(SHOP, KEY, "GET", "https://shop.example/v1/orders")
            assert got.value.code == "host_not_allowed"
            assert call(SHOP, KEY, "GET", f"https://{SHOP_HOST}/v1/orders").host == SHOP_HOST
    with books.connect() as conn:
        with outside.for_books(conn):
            with pytest.raises(Refusal):
                call(SHOP, KEY, "GET", "https://shop.example/v1/orders")
    assert [req.url for req in sent] == ["https://shop.example/v1/orders", f"https://{SHOP_HOST}/v1/orders"]


def _install_columns(engine) -> set[str]:
    with engine.connect() as conn:
        return {c["name"] for c in inspect(conn).get_columns("plugin_install")}


def _to_previous(engine) -> None:
    with engine.begin() as conn:
        # The last core schema before the install record gained person_host.
        command.downgrade(config(conn), "core@0046")
    assert "person_host" not in _install_columns(engine)


@pytest.mark.postgres_only(reason="migration history")
def test_books_at_the_previous_revision_update_and_open(engine, runtime_login):
    """Test 16: books at the previous core revision, with an app switched off, update through the owner update, then
    open; the update's own reads run before the column exists. Every install row keeps its values."""
    with engine.connect() as conn:
        before = {r["name"]: dict(r) for r in conn.execute(select(m.plugin_install)).mappings()}
    assert any(row["status"] == "disabled" for row in before.values())
    _to_previous(engine)
    with engine.connect() as conn:
        plan = books_update._preflight(conn)
    assert plan["pending"] is True
    result = books_update.update(engine, make_url(runtime_login).username)
    assert result["updated"] is True
    assert result["core"][1] == core_head()
    assert "person_host" in _install_columns(engine)
    check_installed(engine)
    with engine.connect() as conn:
        assert core_head() in applied_revisions(conn)
        after = {r["name"]: dict(r) for r in conn.execute(select(m.plugin_install)).mappings()}
    assert after == before


@pytest.mark.postgres_only(reason="migration history")
def test_a_server_start_on_old_books_refuses_with_todays_words(engine, monkeypatch):
    """Test 17: a start on books at the previous revision, whose records an engine release changed, refuses with
    the books-update words, not a database fault."""
    with engine.begin() as conn:
        conn.execute(update(m.plugin_install).where(m.plugin_install.c.name == "sales").values(
            manifest_digest="0" * 64))
    _to_previous(engine)
    clean_books_env(monkeypatch)
    monkeypatch.setattr(app_mod.db, "make_engine", lambda *args, **kwargs: engine)
    with pytest.raises(StartupRefused) as got:
        app_mod.prepare(for_start=True)
    assert "Run `erpclaw-books-update` as the owner to update these books." in str(got.value)
    assert "column" not in str(got.value)

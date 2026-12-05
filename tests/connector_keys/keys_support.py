"""Helpers for the connector key tests: pipe documents, planted plugins and connectors, and books dumps."""
from __future__ import annotations

import json
import os

BOOKS_ENV = ("ERPCLAW_BOOKS_LISTEN", "ERPCLAW_BOOKS_PUBLIC_URL", "ERPCLAW_BOOKS_LINK_REQUEST",
             "ERPCLAW_BOOKS_TOOLS", "ERPCLAW_BOOKS_OPEN_PAGE", "ERPCLAW_BOOKS_DUE_HOUR",
             "ERPCLAW_BOOKS_LOADER", "ERPCLAW_BOOKS_START_AREAS", "ERPCLAW_BOOKS_KEPT_FILE",
             "ERPCLAW_BOOKS_SCHEMA", "ERPCLAW_BOOKS_STATE_DIR")


def clean_books_env(monkeypatch) -> None:
    """Unset every books server setting, so the start runs on its defaults."""
    for name in BOOKS_ENV:
        monkeypatch.delenv(name, raising=False)


def pipe_document(payload: bytes) -> int:
    """The read end of a pipe holding the payload, its write end written and closed."""
    read_fd, write_fd = os.pipe()
    try:
        os.write(write_fd, payload)
    finally:
        os.close(write_fd)
    return read_fd


def keys_document(*entries: dict) -> bytes:
    """One connector-keys-v1 document with the entries, as UTF-8 bytes."""
    return json.dumps({"version": "connector-keys-v1", "keys": list(entries)}).encode("utf-8")


def key_entry(connector: str, key_name: str, value: str) -> dict:
    return {"connectorId": connector, "keyName": key_name, "value": value}


def assert_clean(value: str, *outputs) -> None:
    """The value, and its first eight characters, appear in none of the outputs."""
    for output in outputs:
        rendered = str(output)
        assert value not in rendered
        assert value[:8] not in rendered


def dump_books(engine) -> dict:
    """Every row of every table of the books."""
    from sqlalchemy import MetaData, select

    with engine.connect() as conn:
        actual = MetaData()
        actual.reflect(conn)
        return {t.name: [dict(row) for row in conn.execute(select(t)).mappings()]
                for t in actual.sorted_tables}


def make_manifest(name="extra", **over):
    """A valid manifest for a planted plugin, with the overrides applied."""
    from erpclaw_core.manifest import PUBLISHER, Capabilities, Events, Manifest, Source

    base = dict(name=name, version="1.0.0", publisher=PUBLISHER, distribution=f"erpclaw-{name}",
                licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
                engine=">=0.0.1", after_core_revision="0001", depends={}, conflicts=[], owned_tables=[],
                contracts={}, calls=[], events=Events(emits=[], consumes=[]), slots={}, voucher_types=[],
                capabilities=Capabilities(network=[], files=[]), metrics=[])
    base.update(over)
    return Manifest(**base)


def make_plugin(name="extra", kind="business-module", **over):
    """A planted plugin whose manifest matches its objects."""
    from erpclaw_core.plugins import Plugin

    return Plugin(manifest=make_manifest(name, **over), kind=kind, artifact_digest="0" * 64)


def fill_with(*extra):
    """The real loaded set plus the planted plugins, validated as the loader would."""
    from erpclaw_core.plugins import REGISTRY, Registry

    registry = Registry()
    registry.fill([REGISTRY.plugins[n] for n in REGISTRY.order] + list(extra))
    return registry


PAYMENTS_KEYS = ["stripe_restricted_key", "paypal_client_id", "paypal_client_secret"]
PAYMENTS_HOSTS = ["api.stripe.com", "api-m.paypal.com", "api-m.sandbox.paypal.com"]
BANK_FEEDS_KEYS = ["simplefin_access_url"]
BANK_FEEDS_HOSTS = ["bridge.simplefin.org", "beta-bridge.simplefin.org"]


def make_connector(name, title, key_names, hosts, *, distribution, adds="", sends=""):
    """A planted connector with its key names and hosts, at version 0.0.1 and tier optional."""
    from erpclaw_core.manifest import Capabilities

    planted = make_plugin(name, "connector", version="0.0.1", distribution=distribution, key_names=list(key_names),
                          capabilities=Capabilities(network=list(hosts), files=[]))
    planted.title, planted.adds, planted.sends = title, adds, sends
    return planted


def payments_connector():
    """The online payments connector as the ERPClaw app knows it: three key names, the Stripe and PayPal hosts."""
    return make_connector("payments", "Online payments", PAYMENTS_KEYS, PAYMENTS_HOSTS,
                          distribution="erpclaw-payments",
                          adds="Pay links on invoices, paid by card through your own Stripe or PayPal account.",
                          sends="To your own Stripe or PayPal account: the invoice number, the amount and the "
                                "currency; for PayPal also the customer's name and email.")


def bank_feeds_connector():
    """The bank feeds connector as the ERPClaw app knows it: one key name, the two SimpleFIN Bridge hosts."""
    return make_connector("bank_feeds", "Bank feeds", BANK_FEEDS_KEYS, BANK_FEEDS_HOSTS,
                          distribution="erpclaw-bank-feeds",
                          adds="Bank lines from your own SimpleFIN Bridge account, without a file.",
                          sends="Nothing from your books: the request asks SimpleFIN for your accounts' lines.")


def plant(monkeypatch, *extra):
    """The real loaded set plus the planted plugins, as the loader, the key store and the switch-on card see it.
    A planted plugin the real set already loads is left out, so the fill never holds a name twice."""
    from erpclaw_core import plugin_switch, plugins

    plugins.load_plugins()
    registry = fill_with(*(p for p in extra if p.name not in plugins.REGISTRY.plugins))
    monkeypatch.setattr(plugins, "REGISTRY", registry)
    monkeypatch.setattr(plugin_switch, "REGISTRY", registry)
    return registry


def plant_connectors(monkeypatch):
    """The real loaded set plus the payments and bank feeds connectors."""
    return plant(monkeypatch, payments_connector(), bank_feeds_connector())

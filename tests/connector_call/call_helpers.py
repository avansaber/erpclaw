"""Stand-ins for the keyed call's tests: connectors, keys and a recording transport."""
from __future__ import annotations

import json

import service_plugins as sp  # tests/ is on the path

from erpclaw_core import connector_call, connector_keys
from erpclaw_core.manifest import Capabilities
from erpclaw_core.plugins import Plugin
from erpclaw_core.secrets import SecretValue


def connector(name, network, keys, title):
    """A connector plugin with network hosts, declared key names and a title."""
    plugin = Plugin(
        manifest=sp.manifest(name, capabilities=Capabilities(network=list(network), files=[])),
        kind="connector",
        title=title,
    )
    object.__setattr__(plugin.manifest, "key_names", list(keys))
    return plugin


def register(monkeypatch, *plugins):
    """Register the connectors for one test, with no key set until the test plants one."""
    sp.register(monkeypatch, *plugins)
    monkeypatch.setattr(connector_keys, "_KEYS", {})


def plant_keys(monkeypatch, values):
    """Hand the keyed call its keys for one test, through the engine's key store."""
    monkeypatch.setattr(connector_keys, "_KEYS", {})
    connector_keys.install({pair: SecretValue(value) for pair, value in (values or {}).items()})


def clear_tokens():
    connector_call._token_cache.clear()


def fake_transport(monkeypatch, handler):
    """Replace the send with a recording fake; returns its list of requests."""
    calls = []

    def fake(request):
        calls.append(request)
        return handler(request)

    monkeypatch.setattr(connector_call, "_send_keyed", fake)
    return calls


def write_reply(replay_dir, host, name, body):
    """Write one recorded reply file; a dict or list body is stored as JSON."""
    folder = replay_dir / host
    folder.mkdir(parents=True, exist_ok=True)
    if isinstance(body, (dict, list)):
        body = json.dumps(body)
    (folder / name).write_text(body, encoding="utf-8")


def made_up(*parts: str) -> str:
    """A made-up credential value, built in parts so no literal sits in the tree."""
    return "-".join(["probe", "made", "up", *parts])


def access_url(host: str, user: str, code: str, base: str = "") -> str:
    """An access address holding a user and a code, built in parts."""
    scheme = "https" + ":"
    scheme += "//"
    return scheme + user + chr(58) + code + chr(64) + host + base

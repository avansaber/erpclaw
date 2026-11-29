"""The outside door: only a host the plugin named, and every result carries its source.

No test here reaches the network: every test that gets past the host check replaces
`outside._send` with a fake.
"""
from __future__ import annotations

import socket
import urllib.error
import urllib.parse
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import delete

import service_plugins as sp  # tests/ is on the path
from erpclaw_core import manifest, outside
from erpclaw_core.common import Refusal
from erpclaw_core.db import DEMO_MARK, EVAL_MARK, owner
from erpclaw_core.manifest import Capabilities
from erpclaw_core.plugins import Plugin

PROBE = "outsideprobe"
HOST = "rates.example"
URL = f"https://{HOST}/v1/latest"


def _plugin(network: list[str]) -> Plugin:
    return Plugin(
        manifest=sp.manifest(PROBE, capabilities=Capabilities(network=network, files=[])),
        kind="business-module",
    )


@pytest.fixture
def probe(monkeypatch):
    sp.register(monkeypatch, _plugin([HOST]))
    return PROBE


def _fake_send(monkeypatch, *, payload: bytes = b'{"ok": true}', exc: Exception | None = None):
    """Replace the network with a recording fake; returns its list of (url, timeout) calls."""
    calls: list = []

    def fake(url: str, timeout_s: float) -> bytes:
        calls.append((url, timeout_s))
        if exc is not None:
            raise exc
        return payload

    monkeypatch.setattr(outside, "_send", fake)
    return calls


def _walk_numbers(node: object) -> None:
    """Every number in a parsed reply is a Decimal, never a float or an int."""
    if isinstance(node, Decimal):
        return
    if isinstance(node, bool):
        return
    assert not isinstance(node, (int, float)), f"not exact: {node!r}"
    if isinstance(node, dict):
        for value in node.values():
            _walk_numbers(value)
    elif isinstance(node, (list, tuple)):
        for value in node:
            _walk_numbers(value)


def _write_replay(tmp_path, name: str, body: str) -> None:
    folder = tmp_path / "replay" / HOST
    folder.mkdir(parents=True)
    (folder / f"{name}.json").write_text(body, encoding="utf-8")


def test_unlisted_host_refused(probe, monkeypatch):
    calls = _fake_send(monkeypatch)
    with pytest.raises(Refusal) as got:
        outside.get_json(probe, "https://other.example/v1/latest", replay_key="one")
    assert got.value.code == "host_not_allowed"
    assert "other.example" in got.value.message
    assert probe in got.value.message
    assert calls == []


@pytest.mark.parametrize(
    "url",
    [
        "http://rates.example/v1/latest",
        "https://user@rates.example/v1/latest",
        "https://user:pass@rates.example/v1/latest",
        "https://rates.example:8443/v1/latest",
        "https://rates.example.evil.example/v1/latest",
        "https://xrates.example/v1/latest",
    ],
)
def test_bad_addresses_refused(probe, monkeypatch, url):
    calls = _fake_send(monkeypatch)
    with pytest.raises(Refusal) as got:
        outside.get_json(probe, url, replay_key="one")
    assert got.value.code == "host_not_allowed"
    assert calls == []


def test_unknown_plugin_refused(monkeypatch):
    calls = _fake_send(monkeypatch)
    with pytest.raises(Refusal) as got:
        outside.get_json("nosuchplugin", URL, replay_key="one")
    assert got.value.code == "host_not_allowed"
    assert "nosuchplugin" in got.value.message
    assert calls == []


def test_empty_network_list_refuses_everything(monkeypatch):
    sp.register(monkeypatch, _plugin([]))
    calls = _fake_send(monkeypatch)
    with pytest.raises(Refusal) as got:
        outside.get_json(PROBE, URL, replay_key="one")
    assert got.value.code == "host_not_allowed"
    assert calls == []


def test_uppercase_host_accepted(probe, monkeypatch):
    calls = _fake_send(monkeypatch, payload=b'{"rates": {"USD": 1.08}}')
    fetched = outside.get_json(probe, "https://RATES.EXAMPLE/v1/latest", replay_key="up")
    assert fetched.host == HOST
    assert calls != []


def test_numbers_come_back_decimal(probe, monkeypatch):
    calls = _fake_send(monkeypatch, payload=b'{"rates": {"USD": 1.08, "JPY": 160}}')
    fetched = outside.get_json(probe, URL, replay_key="dec")
    assert fetched.data == {"rates": {"USD": Decimal("1.08"), "JPY": Decimal("160")}}
    _walk_numbers(fetched.data)
    assert calls != []


def test_network_result_carries_source(probe, monkeypatch):
    _fake_send(monkeypatch, payload=b'{"rates": {"USD": 1.08}}')
    before = datetime.now(timezone.utc)
    fetched = outside.get_json(probe, URL, replay_key="src")
    after = datetime.now(timezone.utc)
    assert fetched.host == HOST
    assert isinstance(fetched.fetched_at, datetime)
    assert fetched.fetched_at.tzinfo == timezone.utc
    assert before <= fetched.fetched_at <= after


def test_replay_on_marked_books(probe, monkeypatch, engine, tmp_path):
    _write_replay(tmp_path, "k", '{"base": "EUR", "date": "2026-11-13", "rates": {"USD": 1.08}}')
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay"))
    calls = _fake_send(monkeypatch)
    before = datetime.now(timezone.utc)
    with engine.connect() as conn:
        with outside.for_books(conn):
            fetched = outside.get_json(probe, URL, replay_key="k")
    after = datetime.now(timezone.utc)
    assert fetched.data == {"base": "EUR", "date": "2026-11-13", "rates": {"USD": Decimal("1.08")}}
    _walk_numbers(fetched.data)
    assert fetched.host == HOST
    assert isinstance(fetched.fetched_at, datetime)
    assert fetched.fetched_at.tzinfo == timezone.utc
    assert before <= fetched.fetched_at <= after
    assert calls == []


def test_replay_ignored_on_unmarked_books(probe, monkeypatch, engine, tmp_path):
    _write_replay(tmp_path, "k", '{"src": "file"}')
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay"))
    calls = _fake_send(monkeypatch, payload=b'{"src": "net"}')
    with engine.begin() as conn:
        conn.execute(delete(owner).where(owner.c.mark.in_((DEMO_MARK, EVAL_MARK))))
    with engine.connect() as conn:
        with outside.for_books(conn):
            fetched = outside.get_json(probe, URL, replay_key="k")
    assert fetched.data == {"src": "net"}
    assert len(calls) == 1


def test_replay_setting_without_for_books_raises(probe, monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay"))
    calls = _fake_send(monkeypatch)
    with pytest.raises(RuntimeError) as got:
        outside.get_json(probe, URL, replay_key="k")
    assert "outside.for_books(ctx.conn)" in str(got.value)
    assert calls == []


def test_no_setting_needs_no_for_books(probe, monkeypatch):
    monkeypatch.delenv("ERPCLAW_OUTSIDE_REPLAY_DIR", raising=False)
    calls = _fake_send(monkeypatch, payload=b'{"ok": true}')
    fetched = outside.get_json(probe, URL, replay_key="plain")
    assert fetched.data == {"ok": True}
    assert len(calls) == 1


def test_missing_replay_file_refused(probe, monkeypatch, engine, tmp_path):
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay"))
    calls = _fake_send(monkeypatch)
    with engine.connect() as conn:
        with outside.for_books(conn):
            with pytest.raises(Refusal) as got:
                outside.get_json(probe, URL, replay_key="absent")
    assert got.value.code == "outside_unavailable"
    assert HOST in got.value.message
    assert calls == []


@pytest.mark.parametrize("exc", [TimeoutError("slow"), socket.timeout("slow")])
def test_timeout_refused(probe, monkeypatch, exc):
    calls = _fake_send(monkeypatch, exc=exc)
    with pytest.raises(Refusal) as got:
        outside.get_json(probe, URL, {"symbols": "SECRETABC"}, replay_key="t")
    assert got.value.code == "outside_unavailable"
    assert HOST in got.value.message
    assert "Nothing was changed" in got.value.message
    assert "SECRETABC" not in got.value.message
    assert len(calls) == 1


@pytest.mark.parametrize("status", [302, 500])
def test_bad_status_refused(probe, monkeypatch, status):
    calls = _fake_send(
        monkeypatch,
        exc=urllib.error.HTTPError(URL, status, "trouble", None, None),
    )
    with pytest.raises(Refusal) as got:
        outside.get_json(probe, URL, replay_key="s")
    assert got.value.code == "outside_unavailable"
    assert HOST in got.value.message
    assert len(calls) == 1


def test_non_json_reply_refused(probe, monkeypatch):
    calls = _fake_send(monkeypatch, payload=b"not json")
    with pytest.raises(Refusal) as got:
        outside.get_json(probe, URL, replay_key="j")
    assert got.value.code == "outside_unavailable"
    assert len(calls) == 1


@pytest.mark.parametrize("payload", [b'{"x": NaN}', b'{"x": Infinity}', b'{"x": -Infinity}'])
def test_non_finite_reply_refused(probe, monkeypatch, payload):
    calls = _fake_send(monkeypatch, payload=payload)
    with pytest.raises(Refusal) as got:
        outside.get_json(probe, URL, replay_key="f")
    assert got.value.code == "outside_unavailable"
    assert len(calls) == 1


def test_oversize_reply_refused(probe, monkeypatch):
    calls = _fake_send(monkeypatch, payload=b"0" * (1_000_001 + 1))
    with pytest.raises(Refusal) as got:
        outside.get_json(probe, URL, replay_key="big")
    assert got.value.code == "outside_unavailable"
    assert len(calls) == 1


@pytest.mark.parametrize("key", ["../x", ".hidden", "a/b", "has space", "", "x?y", "a\\b"])
def test_bad_replay_keys_rejected(probe, monkeypatch, key):
    calls = _fake_send(monkeypatch)
    with pytest.raises(ValueError):
        outside.get_json(probe, URL, replay_key=key)
    assert calls == []


def test_params_reach_the_request(probe, monkeypatch):
    calls = _fake_send(monkeypatch, payload=b'{"ok": true}')
    outside.get_json(probe, URL, {"base": "EUR", "symbols": "USD"}, replay_key="p")
    assert len(calls) == 1
    sent_url, timeout_s = calls[0]
    assert timeout_s == 10
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(sent_url).query))
    assert query == {"base": "EUR", "symbols": "USD"}


def test_distribution_is_first_party():
    assert "erpclaw-exchange-rates" in manifest.FIRST_PARTY_DISTRIBUTIONS

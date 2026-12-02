"""Replies written by the naming rule play back in call order."""
from __future__ import annotations

import pytest

import call_helpers as th

from erpclaw_core import outside
from erpclaw_core.connector_call import call, reply_file_name
from tests.support import outside_replay

HOST = "api.stripe.example"
BRIDGE = "bridge.simplefin.example"


@pytest.fixture
def replay_dir(monkeypatch, tmp_path):
    folder = tmp_path / "replay"
    folder.mkdir()
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(folder))
    return folder


@pytest.mark.parametrize(
    ("method", "path", "tag", "n", "name"),
    [
        ("GET", "/v1/checkout/sessions", "gte-1794700800", 1,
         "GET-v1-checkout-sessions-gte-1794700800-n1.json"),
        ("GET", "/v1/checkout/sessions", "gte-1794701040", 2,
         "GET-v1-checkout-sessions-gte-1794701040-n2.json"),
        ("GET", "/v1/balance", "asof-1794700800", 1, "GET-v1-balance-asof-1794700800-n1.json"),
        ("GET", "/v1/payment_links", None, 1, "GET-v1-payment-links-n1.json"),
        ("POST", "/v1/payment_links", None, 2, "POST-v1-payment-links-n2.json"),
        ("GET", "/v2/invoicing/invoices/INV2-PROBE-9", None, 1,
         "GET-v2-invoicing-invoices-INV2-PROBE-9-n1.json"),
        ("GET", "accounts", "bridge-112", 5, "GET-accounts-bridge-112-n5.json"),
    ],
)
def test_names(method, path, tag, n, name):
    assert reply_file_name(method, path, n, tag=tag) == name


def test_tagged_reply_plays(engine, replay_dir, monkeypatch):
    th.register(monkeypatch, th.connector("payprobe", [HOST], ["stripe_key"], "Probe payments"))
    target = outside_replay.write_reply(
        replay_dir, HOST, "GET", "/v1/balance",
        {"object": "balance", "available": [{"amount": 100, "currency": "usd"}]},
        tag="asof-1794700800")
    assert target.name == "GET-v1-balance-asof-1794700800-n1.json"
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    with engine.connect() as conn:
        with outside.for_books(conn):
            answer = call("payprobe", "stripe_key", "GET", f"https://{HOST}/v1/balance",
                          replay_tag="asof-1794700800")
    assert answer.data["object"] == "balance"
    assert calls == []


def test_address_reply_plays_without_key(engine, replay_dir, monkeypatch):
    th.register(monkeypatch, th.connector("bankprobe", [BRIDGE], ["access_key"], "Probe feeds"))
    target = outside_replay.write_reply(
        replay_dir, BRIDGE, "GET", "accounts",
        {"accounts": [{"id": "ACT-1", "balance": "10.00"}]}, tag="feed-7")
    assert target.name == "GET-accounts-feed-7-n1.json"
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    with engine.connect() as conn:
        with outside.for_books(conn):
            answer = call("bankprobe", "access_key", "GET", "accounts", auth="address",
                          replay_tag="feed-7")
    assert answer.data["accounts"][0]["id"] == "ACT-1"
    assert calls == []


def test_text_body_stored_as_is(tmp_path):
    target = outside_replay.write_reply(tmp_path, HOST, "GET", "/v1/balance", "not json{{{")
    assert target.name == "GET-v1-balance-n1.json"
    assert target.read_text(encoding="utf-8") == "not json{{{"

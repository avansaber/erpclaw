"""Missing keys refuse; anything else about the call is the caller's fault."""
from __future__ import annotations

import pytest

import call_helpers as th

from erpclaw_core.common import Refusal
from erpclaw_core.connector_call import call

PLUGIN = "payprobe"
HOST = "api.stripe.example"
URL = f"https://{HOST}/v1/payment_links"
KEY = "stripe_key"


@pytest.fixture
def probe(monkeypatch):
    th.register(monkeypatch, th.connector(PLUGIN, [HOST], [KEY], "Probe payments"))
    return PLUGIN


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_no_key_refuses_and_sends_nothing(probe, monkeypatch, method):
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"ok": true}'))
    with pytest.raises(Refusal) as got:
        call(probe, KEY, method, URL)
    assert got.value.code == "no_key"
    assert got.value.message == "No stripe key is set for Probe payments. Add it in the ERPClaw app's settings."
    assert calls == []


def test_token_names_the_missing_key(monkeypatch):
    host = "api-m.paypal.example"
    th.register(monkeypatch, th.connector(PLUGIN, [host], ["probe_client_id", "probe_client_secret"], "Probe wallet"))
    calls = th.fake_transport(monkeypatch, lambda req: (200, b"{}"))
    with pytest.raises(Refusal) as got_id:
        call(PLUGIN, "probe_client_id", "GET", f"https://{host}/v2/invoices", auth="token",
             token_path="/v1/oauth/token")
    assert got_id.value.code == "no_key"
    assert "probe client id" in got_id.value.message
    th.plant_keys(monkeypatch, {(PLUGIN, "probe_client_id"): "the-id"})
    with pytest.raises(Refusal) as got_secret:
        call(PLUGIN, "probe_client_id", "GET", f"https://{host}/v2/invoices", auth="token",
             token_path="/v1/oauth/token")
    assert got_secret.value.code == "no_key"
    assert "probe client secret" in got_secret.value.message
    assert calls == []


def test_undeclared_key_name_is_rejected(probe, monkeypatch):
    th.plant_keys(monkeypatch, {(PLUGIN, KEY): "secret"})
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"ok": true}'))
    with pytest.raises(ValueError):
        call(probe, "other_key", "GET", URL)
    assert calls == []


def test_token_needs_both_keys_declared(monkeypatch):
    host = "api-m.paypal.example"
    th.register(monkeypatch, th.connector(PLUGIN, [host], ["probe_client_id"], "Probe wallet"))
    th.plant_keys(monkeypatch, {(PLUGIN, "probe_client_id"): "the-id",
                                (PLUGIN, "probe_client_secret"): "the-secret"})
    calls = th.fake_transport(monkeypatch, lambda req: (200, b"{}"))
    with pytest.raises(ValueError):
        call(PLUGIN, "probe_client_id", "GET", f"https://{host}/v2/invoices", auth="token",
             token_path="/v1/oauth/token")
    assert calls == []


@pytest.mark.parametrize("method", ["PUT", "DELETE", "get", ""])
def test_third_method_is_rejected(probe, monkeypatch, method):
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"ok": true}'))
    with pytest.raises(ValueError):
        call(probe, KEY, method, URL)
    assert calls == []


@pytest.mark.parametrize("auth", ["digest", "none", "", "Bearer"])
def test_unknown_auth_is_rejected(probe, monkeypatch, auth):
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"ok": true}'))
    with pytest.raises(ValueError):
        call(probe, KEY, "GET", URL, auth=auth)
    assert calls == []


@pytest.mark.parametrize("idempotency", [("X-Key", "v"), ("idempotency-key", "v"), (None, "v")])
def test_other_header_name_is_rejected(probe, monkeypatch, idempotency):
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"ok": true}'))
    with pytest.raises(ValueError):
        call(probe, KEY, "POST", URL, json_body={"a": 1}, idempotency=idempotency)
    assert calls == []


@pytest.mark.parametrize("idempotency", ["pair", 42, ("Idempotency-Key", "a\nb"), ("Idempotency-Key", 7)])
def test_bad_header_shape_is_rejected(probe, monkeypatch, idempotency):
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"ok": true}'))
    with pytest.raises(ValueError):
        call(probe, KEY, "POST", URL, json_body={"a": 1}, idempotency=idempotency)
    assert calls == []


def test_form_and_json_body_cannot_combine(probe, monkeypatch):
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"ok": true}'))
    with pytest.raises(ValueError):
        call(probe, KEY, "POST", URL, form=[("a", "1")], json_body={"a": 1})
    assert calls == []


@pytest.mark.parametrize("kwargs", [{"form": [("a", "1")]}, {"json_body": {"a": 1}}])
def test_get_carries_no_body(probe, monkeypatch, kwargs):
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"ok": true}'))
    with pytest.raises(ValueError):
        call(probe, KEY, "GET", URL, **kwargs)
    assert calls == []


@pytest.mark.parametrize("tag", ["../x", ".hidden", "a/b", "has space", "", "x?y"])
def test_bad_replay_tag_is_rejected(probe, monkeypatch, tag):
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"ok": true}'))
    with pytest.raises(ValueError):
        call(probe, KEY, "GET", URL, replay_tag=tag)
    assert calls == []


def test_token_needs_its_path(monkeypatch):
    host = "api-m.paypal.example"
    th.register(monkeypatch, th.connector(PLUGIN, [host], ["probe_client_id", "probe_client_secret"], "Probe wallet"))
    calls = th.fake_transport(monkeypatch, lambda req: (200, b"{}"))
    with pytest.raises(ValueError):
        call(PLUGIN, "probe_client_id", "GET", f"https://{host}/v2/invoices", auth="token")
    assert calls == []


def test_address_needs_a_relative_path(monkeypatch):
    host = "bridge.simplefin.example"
    th.register(monkeypatch, th.connector(PLUGIN, [host], ["access_key"], "Probe feeds"))
    th.plant_keys(monkeypatch, {(PLUGIN, "access_key"): th.access_url(host, "user", "pw", "/simplefin")})
    calls = th.fake_transport(monkeypatch, lambda req: (200, b"{}"))
    with pytest.raises(ValueError):
        call(PLUGIN, "access_key", "GET", f"https://{host}/accounts", auth="address")
    assert calls == []

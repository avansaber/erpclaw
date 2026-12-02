"""A key, a token and an access password never leave the request."""
from __future__ import annotations

import base64
import logging
import secrets as random
import traceback

import pytest
from sqlalchemy import MetaData, select

import call_helpers as th

from erpclaw_core import connector_call, outside
from erpclaw_core.common import Refusal
from erpclaw_core.connector_call import call
from erpclaw_core.secrets import SecretValue


@pytest.fixture
def sentinels():
    return {
        "key": "sentinel-key-" + random.token_hex(16),
        "token": "sentinel-token-" + random.token_hex(16),
        "user": "sentinel-user-" + random.token_hex(8),
        "password": "sentinel-password-" + random.token_hex(16),
    }


def _clean(value, *outputs):
    for output in outputs:
        rendered = str(output)
        assert value not in rendered
        assert value[:12] not in rendered


def _dump_books(engine):
    with engine.connect() as conn:
        actual = MetaData()
        actual.reflect(conn)
        return {t.name: [dict(row) for row in conn.execute(select(t)).mappings()]
                for t in actual.sorted_tables}


@pytest.fixture
def probes(monkeypatch, sentinels):
    stripe, paypal, bridge = "api.stripe.example", "api-m.paypal.example", "bridge.simplefin.example"
    th.register(monkeypatch,
                th.connector("payprobe", [stripe, paypal], ["stripe_key", "probe_client_id", "probe_client_secret"],
                             "Probe payments"),
                th.connector("bankprobe", [bridge], ["access_key"], "Probe feeds"))
    th.plant_keys(monkeypatch, {
        ("payprobe", "stripe_key"): sentinels["key"],
        ("payprobe", "probe_client_id"): "probe-id",
        ("payprobe", "probe_client_secret"): "probe-secret",
        ("bankprobe", "access_key"):
            th.access_url(bridge, sentinels["user"], sentinels["password"], "/simplefin"),
    })
    th.clear_tokens()
    yield stripe, paypal, bridge
    th.clear_tokens()


def _handlers(token):
    def handle(request):
        if request.url.endswith("/v1/oauth/token"):
            return (200, f'{{"access_token": "{token}", "expires_in": 3600}}'.encode())
        return (200, b'{"ok": true, "amount": 12}')

    return handle


def test_credentials_stay_in_the_request(probes, monkeypatch, sentinels, caplog, engine):
    stripe, paypal, bridge = probes
    caplog.set_level(logging.DEBUG)
    seen = th.fake_transport(monkeypatch, _handlers(sentinels["token"]))
    answers = [
        call("payprobe", "stripe_key", "GET", f"https://{stripe}/v1/balance"),
        call("payprobe", "probe_client_id", "GET", f"https://{paypal}/v2/invoices", auth="token",
             token_path="/v1/oauth/token"),
        call("bankprobe", "access_key", "GET", "accounts", auth="address"),
    ]
    assert len(seen) == 4  # the token call sends its token request first
    assert dict(seen[0].headers)["Authorization"] == f"Bearer {sentinels['key']}"
    assert f"Bearer {sentinels['token']}" == dict(seen[2].headers)["Authorization"]
    assert dict(seen[3].headers)["Authorization"] == "Basic " + base64.b64encode(
        f"{sentinels['user']}:{sentinels['password']}".encode()).decode("ascii")
    for secret in (sentinels["key"], sentinels["token"], sentinels["user"], sentinels["password"]):
        _clean(secret, caplog.text, answers, [repr(a) for a in answers], [a.data for a in answers],
               [repr(r) for r in seen], _dump_books(engine))
    _clean(sentinels["token"], connector_call._token_cache)
    _clean(sentinels["key"], repr(SecretValue(sentinels["key"])))


def test_refusals_and_tracebacks_hold_no_credential(probes, monkeypatch, sentinels):
    stripe, _paypal, _bridge = probes
    th.register(monkeypatch, th.connector("keyless", [stripe], ["missing_key"], "Keyless"))
    th.fake_transport(monkeypatch, lambda req: (200, b'{"ok": true}'))
    capture = []
    for func in (
        lambda: call("payprobe", "stripe_key", "GET", "https://other.example/v1/x"),
        lambda: call("payprobe", "stripe_key", "POST", "https://other.example/v1/x", json_body={"a": 1}),
        lambda: call("keyless", "missing_key", "GET", f"https://{stripe}/v1/x"),
    ):
        try:
            func()
        except Refusal as refused:
            capture.append(str(refused))
            capture.append(refused.code)
            capture.append(traceback.format_exc())
    assert len(capture) == 9
    assert "other.example" in capture[0]
    _clean(sentinels["key"], *capture)


def test_replay_refusals_hold_no_credential(engine, monkeypatch, tmp_path, sentinels):
    stripe = "api.stripe.example"
    th.register(monkeypatch, th.connector("payprobe", [stripe], ["stripe_key"], "Probe payments"))
    th.plant_keys(monkeypatch, {("payprobe", "stripe_key"): sentinels["key"]})
    folder = tmp_path / "replay"
    folder.mkdir()
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(folder))
    th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    capture = []
    with engine.connect() as conn:
        with outside.for_books(conn):
            for func in (
                lambda: call("payprobe", "stripe_key", "GET", f"https://{stripe}/v1/balance"),
                lambda: call("payprobe", "stripe_key", "POST", f"https://{stripe}/v1/links",
                             json_body={"a": 1}),
            ):
                try:
                    func()
                except Refusal as refused:
                    capture.append(str(refused))
                    capture.append(traceback.format_exc())
    assert len(capture) == 4
    _clean(sentinels["key"], *capture)

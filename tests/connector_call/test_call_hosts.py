"""The host rule and the answer shapes of the keyed call."""
from __future__ import annotations

import socket
import urllib.parse
from datetime import datetime, timezone
from decimal import Decimal

import pytest

import call_helpers as th

from erpclaw_core.common import Refusal
from erpclaw_core.connector_call import call
from erpclaw_core.plugins import PluginRefused

PLUGIN = "payprobe"
HOST = "api.stripe.example"
URL = f"https://{HOST}/v1/payment_links"
KEY = "stripe_key"


@pytest.fixture
def probe(monkeypatch):
    th.register(monkeypatch, th.connector(PLUGIN, [HOST], [KEY], "Probe payments"))
    th.plant_keys(monkeypatch, {(PLUGIN, KEY): th.made_up("bearer")})
    return PLUGIN


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_unlisted_host_refused(probe, monkeypatch, method):
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"ok": true}'))
    with pytest.raises(Refusal) as got:
        call(probe, KEY, method, "https://other.example/v1/latest")
    assert got.value.code == "host_not_allowed"
    assert "other.example" in got.value.message
    assert probe in got.value.message
    assert calls == []


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize(
    "url",
    [
        "http://api.stripe.example/v1/latest",
        "https://user@api.stripe.example/v1/latest",
        th.access_url("api.stripe.example", "user", "pass", "/v1/latest"),
        "https://api.stripe.example:8443/v1/latest",
        "https://api.stripe.example.evil.example/v1/latest",
        "https://xapi.stripe.example/v1/latest",
    ],
)
def test_bad_addresses_refused(probe, monkeypatch, method, url):
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"ok": true}'))
    with pytest.raises(Refusal) as got:
        call(probe, KEY, method, url)
    assert got.value.code == "host_not_allowed"
    assert calls == []


def test_empty_network_list_refuses_everything(monkeypatch):
    # A connector with keys and no named host never loads, so its call reaches nothing.
    with pytest.raises(PluginRefused):
        th.register(monkeypatch, th.connector(PLUGIN, [], [KEY], "Probe payments"))
    th.plant_keys(monkeypatch, {(PLUGIN, KEY): th.made_up("bearer")})
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"ok": true}'))
    with pytest.raises(ValueError):
        call(PLUGIN, KEY, "GET", URL)
    assert calls == []


def test_unknown_plugin_is_a_caller_fault(monkeypatch):
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"ok": true}'))
    with pytest.raises(ValueError):
        call("nosuchplugin", KEY, "GET", URL)
    assert calls == []


def test_uppercase_host_accepted(probe, monkeypatch):
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"ok": true}'))
    answer = call(probe, KEY, "GET", "https://API.STRIPE.EXAMPLE/v1/payment_links")
    assert answer.host == HOST
    assert len(calls) == 1


def test_answer_carries_source_and_exact_numbers(probe, monkeypatch):
    th.fake_transport(monkeypatch, lambda req: (200, b'{"amount": 13500, "rate": 1.08}'))
    before = datetime.now(timezone.utc)
    answer = call(probe, KEY, "GET", URL)
    after = datetime.now(timezone.utc)
    assert answer.data == {"amount": Decimal("13500"), "rate": Decimal("1.08")}
    assert answer.host == HOST
    assert isinstance(answer.fetched_at, datetime)
    assert answer.fetched_at.tzinfo == timezone.utc
    assert before <= answer.fetched_at <= after


@pytest.mark.parametrize("status", [302, 500, 503])
@pytest.mark.parametrize("method,code", [("GET", "outside_unavailable"), ("POST", "outside_no_answer")])
def test_no_answer_statuses_refused(probe, monkeypatch, status, method, code):
    calls = th.fake_transport(monkeypatch, lambda req: (status, b'{"error": "down"}'))
    with pytest.raises(Refusal) as got:
        call(probe, KEY, method, URL)
    assert got.value.code == code
    assert HOST in got.value.message
    assert len(calls) == 1


@pytest.mark.parametrize("method,code", [("GET", "outside_unavailable"), ("POST", "outside_no_answer")])
@pytest.mark.parametrize("exc", [TimeoutError("slow"), socket.timeout("slow"), ConnectionError("down")])
def test_transport_fault_refused(probe, monkeypatch, method, code, exc):
    def handle(request):
        raise exc

    calls = th.fake_transport(monkeypatch, handle)
    with pytest.raises(Refusal) as got:
        call(probe, KEY, method, URL)
    assert got.value.code == code
    assert HOST in got.value.message
    assert len(calls) == 1


@pytest.mark.parametrize("status,body", [(500, b"{}"), (503, b""), (200, b"not json")])
def test_no_answer_from_a_host_that_answered_keeps_its_status(probe, monkeypatch, status, body):
    th.fake_transport(monkeypatch, lambda req: (status, body))
    with pytest.raises(Refusal) as got:
        call(probe, KEY, "GET", URL)
    assert got.value.http_status == status


def test_no_answer_from_a_host_not_reached_has_no_status(probe, monkeypatch):
    def handle(request):
        raise ConnectionError("down")

    th.fake_transport(monkeypatch, handle)
    with pytest.raises(Refusal) as got:
        call(probe, KEY, "GET", URL)
    assert not hasattr(got.value, "http_status")


def test_refusal_texts(probe, monkeypatch):
    th.fake_transport(monkeypatch, lambda req: (500, b"{}"))
    with pytest.raises(Refusal) as get_got:
        call(probe, KEY, "GET", URL)
    assert get_got.value.message == f"{HOST} did not answer. Nothing was changed."
    with pytest.raises(Refusal) as post_got:
        call(probe, KEY, "POST", URL)
    assert post_got.value.message == (
        f"{HOST} did not answer. The request may have reached it; nothing was changed in your books.")


@pytest.mark.parametrize("method,code", [("GET", "outside_unavailable"), ("POST", "outside_no_answer")])
def test_oversize_body_refused(probe, monkeypatch, method, code):
    calls = th.fake_transport(monkeypatch, lambda req: (200, b"x" * (5_000_000 + 1)))
    with pytest.raises(Refusal) as got:
        call(probe, KEY, method, URL)
    assert got.value.code == code
    assert len(calls) == 1


def test_body_at_the_size_limit_parses(probe, monkeypatch):
    payload = b'{"pad": "' + b"x" * (5_000_000 - 11) + b'"}'
    assert len(payload) == 5_000_000
    calls = th.fake_transport(monkeypatch, lambda req: (200, payload))
    answer = call(probe, KEY, "GET", URL)
    assert answer.status == 200
    assert len(calls) == 1


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_4xx_comes_back_as_an_answer(probe, monkeypatch, method):
    calls = th.fake_transport(monkeypatch, lambda req: (429, b'{"error": {"message": "slow down"}}'))
    answer = call(probe, KEY, method, URL)
    assert answer.status == 429
    assert answer.data == {"error": {"message": "slow down"}}
    assert len(calls) == 1


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_4xx_without_json_has_no_data(probe, monkeypatch, method):
    calls = th.fake_transport(monkeypatch, lambda req: (404, b"<html>gone</html>"))
    answer = call(probe, KEY, method, URL)
    assert (answer.status, answer.data) == (404, None)
    assert len(calls) == 1


@pytest.mark.parametrize("method,code", [("GET", "outside_unavailable"), ("POST", "outside_no_answer")])
def test_2xx_without_json_is_no_answer(probe, monkeypatch, method, code):
    calls = th.fake_transport(monkeypatch, lambda req: (200, b"not json"))
    with pytest.raises(Refusal) as got:
        call(probe, KEY, method, URL)
    assert got.value.code == code
    assert len(calls) == 1


def test_params_reach_the_request(probe, monkeypatch):
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"ok": true}'))
    call(probe, KEY, "GET", URL, params={"limit": 100, "created[gte]": 1794700800})
    (request,) = calls
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(request.url).query))
    assert query == {"limit": "100", "created[gte]": "1794700800"}


def test_form_body_keeps_order_and_nesting(probe, monkeypatch):
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"id": "plink_1"}'))
    form = [("line_items[0][price_data][currency]", "usd"), ("line_items[0][quantity]", "1")]
    call(probe, KEY, "POST", URL, form=form, idempotency=("Idempotency-Key", "key-1"))
    (request,) = calls
    assert request.body == urllib.parse.urlencode(form).encode("utf-8")
    headers = dict(request.headers)
    assert headers["Content-Type"] == "application/x-www-form-urlencoded"
    assert headers["Idempotency-Key"] == "key-1"
    assert urllib.parse.parse_qsl(request.body.decode("utf-8")) == form


def test_json_body(probe, monkeypatch):
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"id": "INV-1"}'))
    call(probe, KEY, "POST", URL, json_body={"send_to_recipient": False})
    (request,) = calls
    assert request.body == b'{"send_to_recipient": false}'
    assert dict(request.headers)["Content-Type"] == "application/json"


def test_post_without_body_has_no_content_type(probe, monkeypatch):
    calls = th.fake_transport(monkeypatch, lambda req: (200, b"{}"))
    call(probe, KEY, "POST", URL)
    (request,) = calls
    assert request.body is None
    assert "Content-Type" not in dict(request.headers)


def test_paypal_request_id_header(monkeypatch):
    host = "api-m.paypal.example"
    th.register(monkeypatch, th.connector(PLUGIN, [host], [KEY], "Probe payments"))
    th.plant_keys(monkeypatch, {(PLUGIN, KEY): "secret"})
    calls = th.fake_transport(monkeypatch, lambda req: (200, b"{}"))
    call(PLUGIN, KEY, "POST", f"https://{host}/v2/invoicing/invoices", json_body={"a": 1},
         idempotency=("PayPal-Request-Id", "row-key"))
    (request,) = calls
    assert dict(request.headers)["PayPal-Request-Id"] == "row-key"

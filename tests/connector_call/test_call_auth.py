"""Each credential mode builds its header; the address never holds a credential."""
from __future__ import annotations

import base64
import urllib.parse
from datetime import timedelta

import pytest

import call_helpers as th

from erpclaw_core import common, connector_call
from erpclaw_core.connector_call import call

PLUGIN = "payprobe"
HOST = "api.stripe.example"
URL = f"https://{HOST}/v1/payment_links"
KEY = "stripe_key"
SECRET = th.made_up("bearer")


@pytest.fixture
def probe(monkeypatch):
    th.register(monkeypatch, th.connector(PLUGIN, [HOST], [KEY], "Probe payments"))
    th.plant_keys(monkeypatch, {(PLUGIN, KEY): SECRET})
    return PLUGIN


def _headers(request):
    return dict(request.headers)


def test_bearer_header(probe, monkeypatch):
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"ok": true}'))
    answer = call(probe, KEY, "GET", URL)
    assert answer.status == 200
    assert answer.data == {"ok": True}
    assert answer.host == HOST
    (request,) = calls
    assert request.method == "GET"
    assert request.timeout_s == 10
    assert _headers(request)["Authorization"] == f"Bearer {SECRET}"
    assert _headers(request)["Accept"] == "application/json"
    assert SECRET not in request.url
    assert request.url == URL


def test_basic_header(monkeypatch):
    th.register(monkeypatch, th.connector(PLUGIN, [HOST], [KEY], "Probe payments"))
    th.plant_keys(monkeypatch, {(PLUGIN, KEY): "api_id:api_secret"})
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"ok": true}'))
    call(PLUGIN, KEY, "GET", URL, auth="basic")
    (request,) = calls
    assert _headers(request)["Authorization"] == "Basic " + base64.b64encode(b"api_id:api_secret").decode("ascii")
    assert "api_secret" not in request.url


def test_address_header_and_clean_url(monkeypatch):
    plugin, host = "bankprobe", "bridge.simplefin.example"
    code = th.made_up("code")
    user = "access-" + "user"
    th.register(monkeypatch, th.connector(plugin, [host], ["access_key"], "Probe feeds"))
    th.plant_keys(monkeypatch, {(plugin, "access_key"): th.access_url(host, user, code, "/simplefin")})
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"accounts": []}'))
    answer = call(plugin, "access_key", "GET", "accounts", auth="address",
                  params={"start-date": 1794700800})
    assert answer.status == 200
    assert answer.host == host
    (request,) = calls
    assert _headers(request)["Authorization"] == "Basic " + base64.b64encode(
        f"{user}:{code}".encode()).decode("ascii")
    assert request.url == f"https://{host}/simplefin/accounts?start-date=1794700800"
    assert user not in request.url
    assert code not in request.url


def test_address_joins_base_path_and_decodes_password(monkeypatch):
    plugin, host = "bankprobe", "bridge.simplefin.example"
    th.register(monkeypatch, th.connector(plugin, [host], ["access_key"], "Probe feeds"))
    th.plant_keys(monkeypatch, {(plugin, "access_key"): th.access_url(host, "user", "p%40" + "ss", "/simplefin/")})
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"accounts": []}'))
    call(plugin, "access_key", "GET", "/accounts", auth="address")
    (request,) = calls
    assert request.url == f"https://{host}/simplefin/accounts"
    assert _headers(request)["Authorization"] == "Basic " + base64.b64encode(b"user:p@ss").decode("ascii")


def test_address_without_base_path(monkeypatch):
    plugin, host = "bankprobe", "bridge.simplefin.example"
    th.register(monkeypatch, th.connector(plugin, [host], ["access_key"], "Probe feeds"))
    th.plant_keys(monkeypatch, {(plugin, "access_key"): th.access_url(host, "user", "pw")})
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"accounts": []}'))
    call(plugin, "access_key", "GET", "accounts", auth="address")
    (request,) = calls
    assert request.url == f"https://{host}/accounts"


TOKEN_PLUGIN = "tokenprobe"
TOKEN_HOST = "api-m.paypal.example"
TOKEN_URL = f"https://{TOKEN_HOST}/v2/invoicing/invoices/INV-1"
TOKEN_PATH = "/v1/oauth/token"
ID_KEY = "probe_client_id"
SECRET_KEY = "probe_client_secret"
ID_VALUE = "the-client-id"
SECRET_VALUE = "the-client-secret"


@pytest.fixture
def token_probe(monkeypatch):
    th.register(monkeypatch, th.connector(TOKEN_PLUGIN, [TOKEN_HOST], [ID_KEY, SECRET_KEY], "Probe wallet"))
    th.plant_keys(monkeypatch, {(TOKEN_PLUGIN, ID_KEY): ID_VALUE, (TOKEN_PLUGIN, SECRET_KEY): SECRET_VALUE})
    th.clear_tokens()
    yield TOKEN_PLUGIN
    th.clear_tokens()


def _token_handler(access="tok_first"):
    def handle(request):
        if request.url == f"https://{TOKEN_HOST}{TOKEN_PATH}":
            return (200, f'{{"access_token": "{access}", "expires_in": 3600, "token_type": "Bearer"}}'.encode())
        return (200, b'{"id": "INV-1"}')

    return handle


def test_token_request_shape_and_bearer_use(token_probe, monkeypatch):
    seen = th.fake_transport(monkeypatch, _token_handler())
    answer = call(token_probe, ID_KEY, "GET", TOKEN_URL, auth="token", token_path=TOKEN_PATH)
    assert answer.status == 200
    assert answer.data == {"id": "INV-1"}
    assert len(seen) == 2
    token_request, data_request = seen
    assert token_request.method == "POST"
    assert token_request.url == f"https://{TOKEN_HOST}{TOKEN_PATH}"
    assert _headers(token_request)["Authorization"] == "Basic " + base64.b64encode(
        f"{ID_VALUE}:{SECRET_VALUE}".encode()).decode("ascii")
    assert _headers(token_request)["Content-Type"] == "application/x-www-form-urlencoded"
    assert token_request.body == b"grant_type=client_credentials"
    assert ID_VALUE not in token_request.url
    assert _headers(data_request)["Authorization"] == "Bearer tok_first"


def test_token_fetched_once_and_reused(token_probe, monkeypatch):
    seen = th.fake_transport(monkeypatch, _token_handler())
    first = call(token_probe, ID_KEY, "GET", TOKEN_URL, auth="token", token_path=TOKEN_PATH)
    second = call(token_probe, ID_KEY, "GET", TOKEN_URL, auth="token", token_path=TOKEN_PATH)
    assert first.data == second.data == {"id": "INV-1"}
    token_calls = [r for r in seen if r.url == f"https://{TOKEN_HOST}{TOKEN_PATH}"]
    assert len(token_calls) == 1
    assert len(seen) == 3


def test_token_drawn_again_after_expiry(token_probe, monkeypatch):
    seen = th.fake_transport(monkeypatch, _token_handler())
    call(token_probe, ID_KEY, "GET", TOKEN_URL, auth="token", token_path=TOKEN_PATH)
    for key, (value, _until) in list(connector_call._token_cache.items()):
        connector_call._token_cache[key] = (value, common.now() - timedelta(seconds=1))
    call(token_probe, ID_KEY, "GET", TOKEN_URL, auth="token", token_path=TOKEN_PATH)
    token_calls = [r for r in seen if r.url == f"https://{TOKEN_HOST}{TOKEN_PATH}"]
    assert len(token_calls) == 2


def test_token_cache_is_per_plugin(token_probe, monkeypatch):
    other = "tokenprobe2"
    th.register(monkeypatch, th.connector(other, [TOKEN_HOST], [ID_KEY, SECRET_KEY], "Second wallet"))
    th.plant_keys(monkeypatch, {(TOKEN_PLUGIN, ID_KEY): ID_VALUE, (TOKEN_PLUGIN, SECRET_KEY): SECRET_VALUE,
                                (other, ID_KEY): "other-id", (other, SECRET_KEY): "other-secret"})
    seen = th.fake_transport(monkeypatch, _token_handler())
    call(token_probe, ID_KEY, "GET", TOKEN_URL, auth="token", token_path=TOKEN_PATH)
    call(other, ID_KEY, "GET", TOKEN_URL, auth="token", token_path=TOKEN_PATH)
    assert len([r for r in seen if r.url == f"https://{TOKEN_HOST}{TOKEN_PATH}"]) == 2
    assert len(connector_call._token_cache) == 2


def test_token_401_is_the_answer_and_no_data_call(token_probe, monkeypatch):
    seen = th.fake_transport(
        monkeypatch, lambda req: (401, b'{"error": "invalid_client"}')
        if req.url == f"https://{TOKEN_HOST}{TOKEN_PATH}" else (200, b'{"id": "INV-1"}'))
    answer = call(token_probe, ID_KEY, "GET", TOKEN_URL, auth="token", token_path=TOKEN_PATH)
    assert answer.status == 401
    assert answer.data == {"error": "invalid_client"}
    assert answer.host == TOKEN_HOST
    assert len(seen) == 1


def test_token_401_without_json_has_no_data(token_probe, monkeypatch):
    seen = th.fake_transport(
        monkeypatch, lambda req: (401, b"<html>no</html>")
        if req.url == f"https://{TOKEN_HOST}{TOKEN_PATH}" else (200, b'{"id": "INV-1"}'))
    answer = call(token_probe, ID_KEY, "GET", TOKEN_URL, auth="token", token_path=TOKEN_PATH)
    assert (answer.status, answer.data) == (401, None)
    assert len(seen) == 1


def test_token_failure_without_answer_refuses(token_probe, monkeypatch):
    def handle(request):
        if request.url == f"https://{TOKEN_HOST}{TOKEN_PATH}":
            raise TimeoutError("slow")
        return (200, b'{"id": "INV-1"}')

    seen = th.fake_transport(monkeypatch, handle)
    with pytest.raises(Exception) as got:
        call(token_probe, ID_KEY, "GET", TOKEN_URL, auth="token", token_path=TOKEN_PATH)
    assert got.value.code == "outside_unavailable"
    assert len(seen) == 1

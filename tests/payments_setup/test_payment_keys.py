"""Test an online payments key: the eight Stripe checks, in order, with planted answers."""
from __future__ import annotations

import json
import secrets

import pytest

from conftest import drop_everything, empty_books

from erpclaw_core import connector_call, connector_keys, db, door, setup
from erpclaw_core.secrets import SecretValue

PERMISSIONS = ("payment_links_write", "checkout_session_read", "charge_read", "dispute_read",
               "balance_read", "payout_read", "product_write", "plan_write")
RESOURCES = (("Payment Links", "Write"), ("Checkout Sessions", "Read"), ("Charges", "Read"),
             ("Disputes", "Read"), ("Balance", "Read"), ("Payouts", "Read"), ("Products", "Write"),
             ("Prices", "Write"))
TARGETS = (
    ("POST", "https://api.stripe.com/v1/payment_links"),
    ("GET", "https://api.stripe.com/v1/checkout/sessions?limit=1"),
    ("GET", "https://api.stripe.com/v1/refunds?limit=1"),
    ("GET", "https://api.stripe.com/v1/disputes?limit=1"),
    ("GET", "https://api.stripe.com/v1/balance"),
    ("GET", "https://api.stripe.com/v1/payouts?limit=1"),
    ("POST", "https://api.stripe.com/v1/products"),
    ("POST", "https://api.stripe.com/v1/prices"),
)


@pytest.fixture
def books():
    eng = empty_books()
    try:
        setup.create_company(eng, "Stark Manufacturing")
        db.mark_demo(eng)
        owner = door.person(eng)
        yield eng, owner
    finally:
        connector_keys.clear()
        drop_everything(eng)
        eng.dispose()


@pytest.fixture
def sentinel():
    return "".join(("boundary", "-", secrets.token_hex(20), "é"))


def _script(monkeypatch, answers):
    """Answer the keyed transport from the queue; returns the calls it received."""
    calls = []
    queue = list(answers)

    def fake(request):
        calls.append(request)
        status, body = queue.pop(0)
        return status, body

    monkeypatch.setattr(connector_call, "_send_keyed", fake)
    monkeypatch.delenv("ERPCLAW_OUTSIDE_REPLAY_DIR", raising=False)
    return calls


def _install(key_name="stripe_restricted_key", value="test-key"):
    connector_keys.install({("payments", key_name): SecretValue(value)})


def _target(request):
    """The called method and address, from the transport's request in any of its shapes."""
    url = getattr(request, "full_url", None) or getattr(request, "url", None)
    if url is None and isinstance(request, dict):
        url = request.get("url") or request.get("uri")
    if url is None and isinstance(request, (tuple, list)):
        url = next((p for p in request if isinstance(p, str) and "://" in p), None)
    get_method = getattr(request, "get_method", None)
    if callable(get_method):
        method = get_method()
    else:
        method = getattr(request, "method", None)
        if method is None and isinstance(request, dict):
            method = request.get("method")
    return method, url


def _assert_targets(calls, count=8):
    assert len(calls) == count
    targets = [_target(call) for call in calls]
    assert [url for _, url in targets] == [url for _, url in TARGETS[:count]]
    methods = [method for method, _ in targets]
    if all(method is not None for method in methods):
        assert methods == [method for method, _ in TARGETS[:count]]
    for (method, _), call in zip(TARGETS, calls):
        if method == "POST":
            assert getattr(call, "data", None) is None


def test_eight_checks_in_order_with_planted_ok(books, monkeypatch):
    engine, owner = books
    _install()
    calls = _script(monkeypatch, [(200, b"{}")] * 8)
    out = door.act(engine, "test_payment_keys", {}, owner)
    assert out["kind"] == "read", out
    assert out["data"] == {
        "connectorId": "payments", "keyName": "stripe_restricted_key",
        "checks": [{"permission": permission, "resource": resource, "level": level, "result": "ok"}
                   for permission, (resource, level) in zip(PERMISSIONS, RESOURCES)]}
    assert out["amounts"] == []
    _assert_targets(calls)


def test_named_key_and_verdicts(books, monkeypatch):
    engine, owner = books
    _install()
    answers = [(200, b"{}"), (400, b"{}"), (403, b"{}"), (500, b"{}"), (200, b"{}"),
               (404, b"{}"), (200, b"{}"), (200, b"{}")]
    calls = _script(monkeypatch, answers)
    out = door.act(engine, "test_payment_keys", {"key_name": "stripe_restricted_key"}, owner)
    assert out["kind"] == "read", out
    assert [c["permission"] for c in out["data"]["checks"]] == list(PERMISSIONS)
    assert [c["result"] for c in out["data"]["checks"]] == (
        ["ok", "ok", "missing", "unknown", "ok", "unknown", "ok", "ok"])
    assert out["data"]["keyName"] == "stripe_restricted_key"
    _assert_targets(calls)


def test_refused_key_refuses_the_whole_read(books, monkeypatch):
    engine, owner = books
    _install()
    calls = _script(monkeypatch, [(200, b"{}"), (200, b"{}"), (401, b"{}")])
    out = door.act(engine, "test_payment_keys", {}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "key_refused"), out
    assert out["text"] == "Stripe refused this key."
    assert len(calls) == 3


def test_rate_limit_refuses_the_whole_read(books, monkeypatch):
    engine, owner = books
    _install()
    calls = _script(monkeypatch, [(200, b"{}"), (429, b"{}")])
    out = door.act(engine, "test_payment_keys", {}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "rate_limited"), out
    assert len(calls) == 2


def test_no_key_refuses_without_sending(books, monkeypatch):
    engine, owner = books
    connector_keys.clear()

    def explode(request):
        raise AssertionError("nothing is sent without a key")

    monkeypatch.setattr(connector_call, "_send_keyed", explode)
    monkeypatch.delenv("ERPCLAW_OUTSIDE_REPLAY_DIR", raising=False)
    out = door.act(engine, "test_payment_keys", {}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "no_key"), out


def test_key_name_with_no_checker_refused(books, monkeypatch):
    engine, owner = books
    _install()
    calls = _script(monkeypatch, [(200, b"{}")] * 8)
    out = door.act(engine, "test_payment_keys", {"key_name": "no_such_key"}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "key_test_unavailable"), out
    assert calls == []


def test_sentinel_key_never_leaks(books, monkeypatch, sentinel, caplog):
    engine, owner = books
    _install(value=sentinel)
    poisoned = json.dumps({"error": {"message": f"the key {sentinel} is not allowed"}}).encode()
    _script(monkeypatch, [(200, b"{}"), (403, poisoned), (500, poisoned), (401, poisoned),
                          (200, b"{}"), (200, b"{}"), (200, b"{}"), (200, b"{}")])
    with caplog.at_level("DEBUG"):
        out = door.act(engine, "test_payment_keys", {}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "key_refused"), out
    assert sentinel not in out["text"]
    assert sentinel not in json.dumps(out)
    assert sentinel not in caplog.text
    _script(monkeypatch, [(200, b"{}")] * 7 + [(403, poisoned)])
    with caplog.at_level("DEBUG"):
        out = door.act(engine, "test_payment_keys", {}, owner)
    assert out["kind"] == "read", out
    assert sentinel not in out["text"]
    assert sentinel not in json.dumps(out["data"])
    assert sentinel not in caplog.text

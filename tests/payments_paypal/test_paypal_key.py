"""The PayPal key test: the token step, Invoicing and Reporting, with planted answers."""
from __future__ import annotations

import json

import pytest

from erpclaw_core import door
from erpclaw_core.common import Refusal, company_ctx

import paypal_support as ps
from paypal_support import planted  # noqa: F401  (fixture)

from erpclaw_payments import paypal_key as PK

NAMES = [("oauth", "Access token", "Read"), ("invoicing", "Invoicing", "Write"),
         ("reporting", "Transaction search", "Read")]


def _check(engine):
    with engine.connect() as conn:
        return PK.check_key(company_ctx(conn))


def _results(checks):
    assert [(c["permission"], c["resource"], c["level"]) for c in checks] == NAMES
    return [c["result"] for c in checks]


def test_key_names_and_title():
    assert PK.KEY_NAMES == ("paypal_client_id", "paypal_client_secret")
    assert PK.TITLE == "PayPal"


def test_all_ok_and_the_calls(engine, planted):
    planted.answers((200, {"items": []}), (200, ps.no_transactions()))
    assert _results(_check(engine)) == ["ok", "ok", "ok"]
    token_call = planted.calls[0]
    assert token_call.url == f"https://{ps.HOST}{ps.TOKEN_PATH}"
    invoicing, reporting = planted.data_calls()
    assert (invoicing.method, invoicing.url) == ("GET", f"https://{ps.HOST}/v2/invoicing/invoices?page_size=1")
    assert reporting.method == "GET"
    assert reporting.url == (f"https://{ps.HOST}/v1/reporting/transactions?start_date=2026-10-26T00%3A00%3A00Z"
                             "&end_date=2026-10-26T23%3A59%3A59Z&fields=transaction_info&page_size=1")


def test_forbidden_parts_are_missing(engine, planted):
    planted.answers((403, {"name": "NOT_AUTHORIZED"}), (403, {"name": "NOT_AUTHORIZED"}))
    assert _results(_check(engine)) == ["ok", "missing", "missing"]


def test_other_answers_cannot_be_told(engine, planted):
    planted.answers((422, {"name": "UNPROCESSABLE_ENTITY"}), (200, ps.no_transactions()))
    assert _results(_check(engine)) == ["ok", "unknown", "ok"]


def test_no_answer_is_unknown(engine, planted):
    planted.token = (200, ConnectionError("no route"))
    assert _results(_check(engine)) == ["unknown", "unknown", "unknown"]


def test_refused_token_refuses_the_whole_read(engine, planted):
    planted.token = (401, {"error": "invalid_client", "error_description": ps.CLIENT_SECRET})
    with pytest.raises(Refusal) as caught:
        _check(engine)
    assert caught.value.code == "key_refused"
    assert ps.CLIENT_SECRET not in str(caught.value)
    assert planted.data_calls() == []


def test_rate_limit_refuses_the_whole_read(engine, planted):
    planted.answers((429, {"name": "RATE_LIMIT_REACHED"}))
    with pytest.raises(Refusal) as caught:
        _check(engine)
    assert caught.value.code == "rate_limited"


def test_secret_and_token_never_leak(engine, planted, caplog):
    planted.answers((403, {"message": f"{ps.CLIENT_SECRET} {ps.TOKEN}"}), (200, ps.no_transactions()))
    with caplog.at_level("DEBUG"):
        checks = _check(engine)
    shown = json.dumps(checks)
    for secret in (ps.CLIENT_ID, ps.CLIENT_SECRET, ps.TOKEN):
        assert secret not in shown
        assert secret not in caplog.text


def test_through_the_door_when_the_key_read_knows_paypal(engine, planted):
    planted.answers((200, {"items": []}), (200, ps.no_transactions()))
    out = door.act(engine, "test_payment_keys", {"key_name": "paypal_client_id"}, door.person(engine))
    assert out["kind"] == "read", out
    assert out["data"]["keyName"] == "paypal_client_id"
    assert [c["result"] for c in out["data"]["checks"]] == ["ok", "ok", "ok"]

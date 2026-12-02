"""The shared key check answer: its shape and its mapping of provider outcomes."""
from __future__ import annotations

import pytest

from erpclaw_core import connector_keys


def test_probe_error_maps_the_first_call():
    assert connector_keys.key_test_probe_error(200) is None
    assert connector_keys.key_test_probe_error(201) is None
    assert connector_keys.key_test_probe_error(400) is None
    assert connector_keys.key_test_probe_error(401) == "key_refused"
    assert connector_keys.key_test_probe_error(403) == "key_refused"
    assert connector_keys.key_test_probe_error("unreachable") == "unreachable"
    assert connector_keys.key_test_probe_error(429) == "rate_limited"
    assert connector_keys.key_test_probe_error("rate_limited") == "rate_limited"
    assert connector_keys.key_test_probe_error(404) == "unknown"
    assert connector_keys.key_test_probe_error(500) == "unknown"


def test_check_result_maps_one_permission_call():
    assert connector_keys.key_test_check_result(200) == "ok"
    assert connector_keys.key_test_check_result(201) == "ok"
    assert connector_keys.key_test_check_result(400) == "ok"
    assert connector_keys.key_test_check_result(403) == "missing"
    assert connector_keys.key_test_check_result(401) == "unknown"
    assert connector_keys.key_test_check_result(429) == "unknown"
    assert connector_keys.key_test_check_result("unreachable") == "unknown"
    assert connector_keys.key_test_check_result(500) == "unknown"


def _check(permission="payment_links_write", result="ok"):
    return {"permission": permission, "resource": "Payment Links", "level": "write", "result": result}


def test_answer_builds_the_versioned_shape_in_order():
    answer = connector_keys.key_test_answer(
        "payments", "stripe_restricted_key", error=None,
        checks=[_check("payment_links_write", "ok"), _check("balance_read", "missing"),
                _check("payout_read", "unknown")])
    assert answer == {
        "version": "connector-key-test-v1",
        "connectorId": "payments",
        "keyName": "stripe_restricted_key",
        "error": None,
        "checks": [
            {"permission": "payment_links_write", "resource": "Payment Links", "level": "write",
             "result": "ok"},
            {"permission": "balance_read", "resource": "Payment Links", "level": "write",
             "result": "missing"},
            {"permission": "payout_read", "resource": "Payment Links", "level": "write",
             "result": "unknown"},
        ],
    }


@pytest.mark.parametrize("error", ["no_key", "key_refused", "unreachable", "rate_limited", "unknown"])
def test_answer_carries_each_known_error(error):
    answer = connector_keys.key_test_answer("bank_feeds", "simplefin_access_url", error=error,
                                            checks=[_check("accounts_read", "unknown")])
    assert answer["error"] == error
    assert answer["version"] == "connector-key-test-v1"


def test_single_call_connector_reports_refusal_as_the_answer_error():
    error = connector_keys.key_test_probe_error(403)
    assert error == "key_refused"
    answer = connector_keys.key_test_answer("bank_feeds", "simplefin_access_url", error=error,
                                            checks=[_check("accounts_read", "unknown")])
    assert answer["error"] == "key_refused"
    assert answer["checks"][0]["result"] == "unknown"


def test_answer_refuses_unknown_shapes():
    with pytest.raises(ValueError):
        connector_keys.key_test_answer("payments", "stripe_restricted_key", error="bad",
                                       checks=[_check()])
    with pytest.raises(ValueError):
        connector_keys.key_test_answer("payments", "stripe_restricted_key", error=None,
                                       checks=[{**_check(), "result": "bad"}])
    with pytest.raises(ValueError):
        connector_keys.key_test_answer("payments", "stripe_restricted_key", error=None,
                                       checks=[{**_check(), "extra": 1}])
    with pytest.raises(ValueError):
        connector_keys.key_test_answer("", "stripe_restricted_key", error=None, checks=[_check()])
    with pytest.raises(ValueError):
        connector_keys.key_test_answer("payments", "", error=None, checks=[_check()])


def test_answer_holds_no_key_material():
    secret = "sk-live-" + "q" * 32
    answer = connector_keys.key_test_answer("payments", "stripe_restricted_key", error=None,
                                            checks=[_check()])
    assert secret not in repr(answer)
    assert secret[:8] not in repr(answer)

"""One refusal for each refused answer: the key, the rate limit, the refusal, the unreadable body."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from erpclaw_core.common import Refusal
from erpclaw_core.connector_call import Answer, refusal_for


def _answer(status, data):
    return Answer(status, data, "provider.example", datetime(2026, 11, 15, tzinfo=timezone.utc))


QUOTED = "-".join(["probe", "quoted", "key"])


def test_refused_key():
    refused = refusal_for(_answer(401, {"error": {"message": "Invalid API key " + QUOTED}}))
    assert isinstance(refused, Refusal)
    assert refused.code == "key_refused"
    assert "refused this key" in refused.message
    assert QUOTED not in refused.message


def test_refused_key_without_readable_body():
    refused = refusal_for(_answer(401, None))
    assert refused.code == "key_refused"


def test_rate_limited():
    refused = refusal_for(_answer(429, {"error": {"message": "Too many requests for " + QUOTED}}))
    assert isinstance(refused, Refusal)
    assert refused.code == "rate_limited"
    assert QUOTED not in refused.message


def test_rate_limited_without_readable_body():
    refused = refusal_for(_answer(429, None))
    assert refused.code == "rate_limited"


@pytest.mark.parametrize("status", [400, 403, 404, 422])
def test_other_4xx_refused(status):
    refused = refusal_for(_answer(status, {"error": {"message": "no such link"}}))
    assert refused.code == "provider_refused"
    assert "nothing was changed" in refused.message
    assert "no such link" not in refused.message


def test_unreadable_body():
    refused = refusal_for(_answer(404, None))
    assert refused.code == "provider_answer_bad"
    assert "could not be read" in refused.message


def test_ok_answer_is_for_caller():
    assert refusal_for(_answer(200, {"ok": True})) is None


def test_refusal_raises_with_its_code():
    refused = refusal_for(_answer(401, {"error": "bad"}))
    assert refused is not None
    with pytest.raises(Refusal) as got:
        raise refused
    assert got.value.code == "key_refused"

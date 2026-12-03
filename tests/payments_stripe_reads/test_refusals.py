"""Refusals: key, rate limit, provider answers and pass-through."""

from __future__ import annotations

import pytest

from erpclaw_core.common import Refusal, company_ctx
from erpclaw_payments import stripe_reads
from erpclaw_payments.findings import Watch
from tests.support.books import changed, picture

from stripe_reads_support import answer_4xx, fake_call, replay_dir, store  # fixtures, used by argument name

HOST = "api.stripe.com"
CURSOR = "1794700800"
DAY = 1794700800
WATCH = Watch(invoices=("INV-2026-00901",), charges=("ch_own_11",))


@pytest.mark.parametrize("status", [401, 403])
def test_key_refused(engine, fake_call, answer_4xx, status):
    answer_4xx(status)
    before = picture(engine)
    with engine.connect() as conn:
        with pytest.raises(Refusal) as got:
            stripe_reads.read(company_ctx(conn), "sessions", CURSOR, DAY, WATCH)
    assert got.value.code == "key_refused"
    assert "SENTINEL-XYZ" not in got.value.message
    assert changed(before, picture(engine)) == {}


def test_rate_limited(engine, fake_call, answer_4xx):
    answer_4xx(429)
    with engine.connect() as conn:
        with pytest.raises(Refusal) as got:
            stripe_reads.read(company_ctx(conn), "sessions", CURSOR, DAY, WATCH)
    assert got.value.code == "rate_limited"
    assert "SENTINEL-XYZ" not in got.value.message


def test_other_4xx_is_provider_refused(engine, fake_call, answer_4xx):
    answer_4xx(404)
    with engine.connect() as conn:
        with pytest.raises(Refusal) as got:
            stripe_reads.read(company_ctx(conn), "sessions", CURSOR, DAY, WATCH)
    assert got.value.code == "provider_refused"
    assert "SENTINEL-XYZ" not in got.value.message


def test_balance_401_is_key_refused(engine, fake_call, answer_4xx):
    answer_4xx(401)
    with engine.connect() as conn:
        with pytest.raises(Refusal) as got:
            stripe_reads.read(company_ctx(conn), "balance", CURSOR, DAY, WATCH)
    assert got.value.code == "key_refused"


@pytest.mark.parametrize("code", ["outside_budget", "outside_time", "outside_closed"])
def test_run_limits_pass_through(engine, fake_call, monkeypatch, code):
    def _closed(*args, **kwargs):
        raise Refusal("the run is closed", code)

    monkeypatch.setattr(fake_call, "call", _closed)
    with engine.connect() as conn:
        with pytest.raises(Refusal) as got:
            stripe_reads.read(company_ctx(conn), "sessions", CURSOR, DAY, WATCH)
    assert got.value.code == code
    assert got.value.message == "the run is closed"


def test_wrong_list_shape_is_bad(engine, fake_call, store):
    store(HOST, "GET-v1-refunds-gte-1794700800-n1.json", {"object": "list", "has_more": False, "data": {}})
    with engine.connect() as conn:
        with pytest.raises(Refusal) as got:
            stripe_reads.read(company_ctx(conn), "refunds", CURSOR, DAY, WATCH)
    assert got.value.code == "provider_answer_bad"


def test_unknown_resource_and_cursor(engine):
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(ValueError):
            stripe_reads.read(ctx, "nope", CURSOR, DAY, WATCH)
        with pytest.raises(ValueError):
            stripe_reads.read(ctx, "sessions", "not-a-time", DAY, WATCH)

"""The shared read helpers: the company day, minor units and the list pager."""

from __future__ import annotations

import dataclasses
import types
from datetime import date
from decimal import Decimal

import pytest

from erpclaw_core.common import Refusal, company_ctx
from erpclaw_payments import findings

from stripe_reads_support import (  # fixtures, used by argument name
    answer_4xx,
    fake_call,
    replay_dir,
    shapes,
    store,
)

HOST = "api.stripe.com"


def test_company_day_follows_company_zone(engine):
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        assert findings.company_day(ctx, 1794700860) == date(2026, 11, 15)
        utc = dataclasses.replace(ctx, extra={"time_zone": "UTC"})
        auckland = dataclasses.replace(ctx, extra={"time_zone": "Pacific/Auckland"})
    assert findings.company_day(utc, 1794657600) == date(2026, 11, 14)
    assert findings.company_day(auckland, 1794657600) == date(2026, 11, 15)


def test_company_day_refuses_a_bad_stamp(engine):
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        for bad in ("not-a-time", True, None):
            with pytest.raises(Refusal) as got:
                findings.company_day(ctx, bad)
            assert got.value.code == "provider_answer_bad"


def test_amount_from_minor():
    assert findings.amount_from_minor(20000, "usd", allow_negative=False, require_positive=True) == Decimal(
        "200.00"
    )
    assert findings.amount_from_minor(5000, "jpy", allow_negative=False, require_positive=True) == Decimal("5000")
    assert findings.amount_from_minor(0, "usd", allow_negative=False, require_positive=False) == Decimal("0.00")
    bad = [
        (20000, "xxn", {"allow_negative": False, "require_positive": True}),
        (20.5, "usd", {"allow_negative": False, "require_positive": True}),
        (-5, "usd", {"allow_negative": False, "require_positive": False}),
        (0, "usd", {"allow_negative": False, "require_positive": True}),
    ]
    for minor, currency, kw in bad:
        with pytest.raises(Refusal) as got:
            findings.amount_from_minor(minor, currency, **kw)
        assert got.value.code == "provider_answer_bad"


def test_minor_from_amount():
    assert findings.minor_from_amount(Decimal("200.00"), "usd") == 20000
    assert findings.minor_from_amount(Decimal("5000"), "JPY") == 5000
    assert findings.minor_from_amount(200, "usd") == 20000
    with pytest.raises(ValueError):
        findings.minor_from_amount(Decimal("10.001"), "usd")
    with pytest.raises(ValueError):
        findings.minor_from_amount(Decimal("10.00"), "xxn")
    with pytest.raises(ValueError):
        findings.minor_from_amount(Decimal("-1.00"), "usd")


def test_pages_without_tag_follow_starting_after(fake_call, store, shapes):
    store(
        HOST,
        "GET-v1-payment-links-n1.json",
        shapes.listing(
            "/v1/payment_links",
            [{"id": "plink_own_1", "object": "payment_link", "active": True}],
            has_more=True,
        ),
    )
    store(
        HOST,
        "GET-v1-payment-links-n2.json",
        shapes.listing("/v1/payment_links", [{"id": "plink_own_2", "object": "payment_link", "active": False}]),
    )
    objects = findings.stripe_pages("/v1/payment_links", {"limit": 100}, None)
    assert [item["id"] for item in objects] == ["plink_own_1", "plink_own_2"]
    first, second = fake_call.impl.calls
    assert first["tag"] is None
    assert second["tag"] is None
    assert "starting_after" not in first["params"]
    assert second["params"]["starting_after"] == "plink_own_1"


@pytest.mark.parametrize(
    "status,code",
    [(401, "key_refused"), (403, "key_refused"), (429, "rate_limited"), (404, "provider_refused")],
)
def test_single_call_maps_statuses(fake_call, answer_4xx, status, code):
    answer_4xx(status)
    with pytest.raises(Refusal) as got:
        findings.stripe_get("/v1/balance", None, "asof-1794700800")
    assert got.value.code == code
    assert "SENTINEL-XYZ" not in got.value.message


def test_single_call_refuses_a_body_it_cannot_read(fake_call, monkeypatch):
    def _call(*args, **kwargs):
        return types.SimpleNamespace(status=200, data=["not", "a", "dict"])

    monkeypatch.setattr(fake_call, "call", _call)
    with pytest.raises(Refusal) as got:
        findings.stripe_get("/v1/balance", None, "asof-1794700800")
    assert got.value.code == "provider_answer_bad"

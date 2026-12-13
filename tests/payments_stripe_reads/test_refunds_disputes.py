"""Refunds and disputes: findings, fees and the open-dispute cursor."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from erpclaw_core.common import Refusal, company_ctx
from erpclaw_payments import stripe_reads
from erpclaw_payments.findings import Watch

from stripe_reads_support import fake_call, replay_dir, shapes, store  # fixtures, used by argument name

HOST = "api.stripe.com"
CURSOR = "1794700800"
DAY = 1794700800


def test_refund_of_known_charge(engine, fake_call, store, shapes):
    store(
        HOST,
        "GET-v1-refunds-gte-1794700800-n1.json",
        shapes.listing(
            "/v1/refunds",
            [shapes.refund("re_own_11", 1794700860, "ch_own_11", 20000)],
        ),
    )
    watch = Watch(invoices=(), charges=("ch_own_11",))
    with engine.connect() as conn:
        page = stripe_reads.read(company_ctx(conn), "refunds", CURSOR, DAY, watch)
    assert page.seen == {"refunds": 1}
    assert page.cursor == "1794700860"
    (found,) = page.findings
    assert found.kind == "refund"
    assert found.object_id == "re_own_11"
    assert found.charge_id == "ch_own_11"
    assert found.currency == "USD"
    assert found.amount == Decimal("200.00")
    assert found.fee is None
    assert found.occurred_on == date(2026, 11, 15)
    (call,) = fake_call.impl.calls
    assert call["tag"] == "gte-1794700800"
    assert call["params"]["limit"] == 100


def test_pending_refunds_give_nothing(engine, fake_call, store, shapes):
    store(
        HOST,
        "GET-v1-refunds-gte-1794700800-n1.json",
        shapes.listing(
            "/v1/refunds",
            [
                shapes.refund("re_own_21", 1794700860, "ch_own_xx", 20000),
                shapes.refund("re_own_22", 1794700920, "ch_own_11", 9000, status="pending"),
            ],
        ),
    )
    watch = Watch(invoices=(), charges=("ch_own_11",))
    with engine.connect() as conn:
        page = stripe_reads.read(company_ctx(conn), "refunds", CURSOR, DAY, watch)
    assert [(found.object_id, found.charge_id) for found in page.findings] == [("re_own_21", "ch_own_xx")]
    assert page.seen == {"refunds": 2}
    assert page.cursor == "1794700920"


def test_dispute_opened_then_lost_with_fee(engine, fake_call, store, shapes):
    store(
        HOST,
        "GET-v1-disputes-gte-1794700800-n1.json",
        shapes.listing(
            "/v1/disputes",
            [shapes.dispute("du_own_31", 1794700860, "ch_own_31", 12000, status="warning_needs_response")],
        ),
    )
    watch = Watch(invoices=(), charges=("ch_own_31",))
    with engine.connect() as conn:
        first = stripe_reads.read(company_ctx(conn), "disputes", CURSOR, DAY, watch)
    assert [f.kind for f in first.findings] == ["dispute_opened"]
    assert first.findings[0].fee is None
    assert first.cursor == "1794700860"

    store(
        HOST,
        "GET-v1-disputes-gte-1794700860-n2.json",
        shapes.listing(
            "/v1/disputes",
            [
                {
                    "id": "du_own_31",
                    "object": "dispute",
                    "amount": 12000,
                    "balance_transactions": [
                        {"id": "txn_own_a", "fee": 1000},
                        {"id": "txn_own_b", "fee": 500},
                    ],
                    "charge": "ch_own_31",
                    "created": 1794700980,
                    "currency": "usd",
                    "metadata": {},
                    "status": "lost",
                }
            ],
        ),
    )
    with engine.connect() as conn:
        second = stripe_reads.read(company_ctx(conn), "disputes", first.cursor, DAY, watch)
    assert [f.kind for f in second.findings] == ["dispute_lost"]
    assert second.findings[0].fee == Decimal("15.00")
    assert second.findings[0].amount == Decimal("120.00")


def test_dispute_won(engine, fake_call, store, shapes):
    store(
        HOST,
        "GET-v1-disputes-gte-1794700800-n1.json",
        shapes.listing(
            "/v1/disputes",
            [shapes.dispute("du_own_41", 1794700860, "ch_own_41", 9000, status="won")],
        ),
    )
    watch = Watch(invoices=(), charges=("ch_own_41",))
    with engine.connect() as conn:
        page = stripe_reads.read(company_ctx(conn), "disputes", CURSOR, DAY, watch)
    assert [f.kind for f in page.findings] == ["dispute_won"]
    assert page.findings[0].fee is None
    assert page.cursor == "1794700860"


def test_disputes_cursor_stays_on_oldest_open(engine, fake_call, store, shapes):
    store(
        HOST,
        "GET-v1-disputes-gte-1794700800-n1.json",
        shapes.listing(
            "/v1/disputes",
            [
                shapes.dispute("du_own_51", 1794700860, "ch_own_51", 12000, status="needs_response"),
                shapes.dispute("du_own_52", 1794700980, "ch_own_52", 9000, status="lost", fee=1500),
            ],
        ),
    )
    watch = Watch(invoices=(), charges=("ch_own_51", "ch_own_52"))
    with engine.connect() as conn:
        page = stripe_reads.read(company_ctx(conn), "disputes", CURSOR, DAY, watch)
    assert [f.kind for f in page.findings] == ["dispute_opened", "dispute_lost"]
    assert page.cursor == "1794700860"


def test_disputes_cursor_moves_when_none_open(engine, fake_call, store, shapes):
    store(
        HOST,
        "GET-v1-disputes-gte-1794700800-n1.json",
        shapes.listing(
            "/v1/disputes",
            [
                shapes.dispute("du_own_61", 1794700860, "ch_own_61", 9000, status="won"),
                shapes.dispute("du_own_62", 1794700980, "ch_own_62", 9000, status="lost", fee=1500),
            ],
        ),
    )
    watch = Watch(invoices=(), charges=("ch_own_61", "ch_own_62"))
    with engine.connect() as conn:
        page = stripe_reads.read(company_ctx(conn), "disputes", CURSOR, DAY, watch)
    assert page.cursor == "1794700980"


def test_lost_dispute_without_fee_lines_is_bad(engine, fake_call, store, shapes):
    bad = shapes.dispute("du_own_71", 1794700860, "ch_own_71", 12000, status="lost", fee=1500)
    del bad["balance_transactions"]
    store(HOST, "GET-v1-disputes-gte-1794700800-n1.json", shapes.listing("/v1/disputes", [bad]))
    watch = Watch(invoices=(), charges=("ch_own_71",))
    with engine.connect() as conn:
        with pytest.raises(Refusal) as got:
            stripe_reads.read(company_ctx(conn), "disputes", CURSOR, DAY, watch)
    assert got.value.code == "provider_answer_bad"

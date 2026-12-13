"""Payouts and the balance: findings, arrival days and totals by currency."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from erpclaw_core.common import Refusal, company_ctx
from erpclaw_payments import stripe_reads
from erpclaw_payments.findings import Watch
from tests.support.books import changed, picture

from stripe_reads_support import fake_call, replay_dir, shapes, store  # fixtures, used by argument name

HOST = "api.stripe.com"
CURSOR = "1794700800"
DAY = 1794700800


def test_payouts_failed_and_canceled_close(engine, fake_call, store, shapes):
    store(
        HOST,
        "GET-v1-payouts-gte-1794700800-n1.json",
        shapes.listing(
            "/v1/payouts",
            [
                shapes.payout("po_own_11", 1794700860, 1794787200, 11622),
                shapes.payout("po_own_12", 1794700920, 1794787200, 5000, status="in_transit"),
                shapes.payout("po_own_13", 1794700980, 1794787200, 7000, status="failed"),
                shapes.payout("po_own_14", 1794701040, 1794787200, 8000, status="canceled"),
            ],
        ),
    )
    with engine.connect() as conn:
        page = stripe_reads.read(company_ctx(conn), "payouts", CURSOR, DAY, Watch(invoices=(), charges=()))
    assert [(f.object_id, f.kind) for f in page.findings] == [
        ("po_own_11", "payout"),
        ("po_own_12", "payout"),
        ("po_own_13", "payout_failed"),
        ("po_own_14", "payout_failed"),
    ]
    assert [f.amount for f in page.findings[2:]] == [Decimal("70.00"), Decimal("80.00")]
    assert page.seen == {"payouts": 4}
    assert page.cursor == "1794700860"
    first = page.findings[0]
    assert first.kind == "payout"
    assert first.invoice is None
    assert first.charge_id is None
    assert first.amount == Decimal("116.22")
    assert first.occurred_on == date(2026, 11, 15)
    assert first.arrival_on == date(2026, 11, 16)


def test_a_paid_payout_holds_the_cursor_until_it_is_final(engine, fake_call, store, shapes):
    """A paid payout that arrived is not final while Stripe can still fail it: until the day after the 5th business
    day after its arrival. Until then it holds the cursor, so the next read sees it again. This test pinned before
    that a paid payout that arrived moved the cursor on; it changed with the rule. One whose window passed holds
    nothing, nor one in another currency than the books, which never posts here; once every one is final, the
    cursor moves to the newest."""
    listed = shapes.listing(
        "/v1/payouts",
        [
            shapes.payout("po_own_44", 1794700800, 1794700800, 4000, "eur"),
            shapes.payout("po_own_41", 1794700860, 1794700800, 11622),
            shapes.payout("po_own_42", 1794700920, 1794614400, 5000),
            shapes.payout("po_own_43", 1794700980, 1793923200, 7000),
        ],
    )
    store(HOST, "GET-v1-payouts-gte-1794700800-n1.json", listed)
    store(HOST, "GET-v1-payouts-gte-1794700800-n2.json", listed)
    with engine.connect() as conn:
        page = stripe_reads.read(company_ctx(conn), "payouts", CURSOR, DAY, Watch(invoices=(), charges=()))
        later = stripe_reads.read(company_ctx(conn), "payouts", CURSOR, DAY + 10 * 86400,
                                  Watch(invoices=(), charges=()))
    assert [f.object_id for f in page.findings] == ["po_own_44", "po_own_41", "po_own_42", "po_own_43"]
    assert all(f.kind == "payout" for f in page.findings)
    assert page.cursor == "1794700860"
    assert later.cursor == "1794700980"


def test_jpy_payout(engine, fake_call, store, shapes):
    store(
        HOST,
        "GET-v1-payouts-gte-1794700800-n1.json",
        shapes.listing("/v1/payouts", [shapes.payout("po_own_21", 1794700860, 1794787200, 5000, "jpy")]),
    )
    with engine.connect() as conn:
        page = stripe_reads.read(company_ctx(conn), "payouts", CURSOR, DAY, Watch(invoices=(), charges=()))
    (found,) = page.findings
    assert found.currency == "JPY"
    assert found.amount == Decimal("5000")


def test_payout_without_arrival_is_bad(engine, fake_call, store, shapes):
    bad = shapes.payout("po_own_31", 1794700860, 1794787200, 11622)
    del bad["arrival_date"]
    store(HOST, "GET-v1-payouts-gte-1794700800-n1.json", shapes.listing("/v1/payouts", [bad]))
    with engine.connect() as conn:
        with pytest.raises(Refusal) as got:
            stripe_reads.read(company_ctx(conn), "payouts", CURSOR, DAY, Watch(invoices=(), charges=()))
    assert got.value.code == "provider_answer_bad"


def test_balance_sums_available_and_pending_by_currency(engine, fake_call, store, shapes):
    store(
        HOST,
        "GET-v1-balance-asof-1794700800-n1.json",
        shapes.balance_doc(
            [{"amount": 10000, "currency": "usd"}, {"amount": 50000, "currency": "eur"}],
            [{"amount": 2500, "currency": "usd"}, {"amount": 3000, "currency": "jpy"}],
        ),
    )
    before = picture(engine)
    with engine.connect() as conn:
        page = stripe_reads.read(company_ctx(conn), "balance", CURSOR, DAY, Watch(invoices=(), charges=()))
    assert changed(before, picture(engine)) == {}
    assert page.findings == ()
    assert page.seen == {}
    assert page.cursor == CURSOR
    assert page.balance == {"USD": Decimal("125.00"), "EUR": Decimal("500.00"), "JPY": Decimal("3000")}
    (call,) = fake_call.impl.calls
    assert call["url"] == "https://api.stripe.com/v1/balance"
    assert call["tag"] == "asof-1794700800"


def test_balance_holds_a_negative_total(engine, fake_call, store, shapes):
    store(
        HOST,
        "GET-v1-balance-asof-1794700800-n1.json",
        shapes.balance_doc([{"amount": -1878, "currency": "usd"}], []),
    )
    with engine.connect() as conn:
        page = stripe_reads.read(company_ctx(conn), "balance", CURSOR, DAY, Watch(invoices=(), charges=()))
    assert page.balance == {"USD": Decimal("-18.78")}

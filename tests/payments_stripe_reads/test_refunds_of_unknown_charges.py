"""The refunds read keeps a refund of a charge no paid result of these books names, and holds its cursor at the
oldest pending refund; the disputes read still keeps only the disputes of watched charges."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from erpclaw_core.common import company_ctx
from erpclaw_payments import stripe_reads
from erpclaw_payments.findings import Watch

from stripe_reads_support import fake_call, replay_dir, shapes, store  # fixtures, used by argument name

HOST = "api.stripe.com"
CURSOR = "1794700800"
DAY = 1794700800
NOTHING_WATCHED = Watch(invoices=(), charges=())


def test_a_refund_of_an_unwatched_charge_is_a_finding_and_a_pending_one_is_read_again(engine, fake_call, store,
                                                                                         shapes):
    store(
        HOST,
        "GET-v1-refunds-gte-1794700800-n1.json",
        shapes.listing(
            "/v1/refunds",
            [
                shapes.refund("re_own_31", 1794700860, "ch_own_31", 13500),
                shapes.refund("re_own_32", 1794700920, "ch_own_32", 4000, status="pending"),
                shapes.refund("re_own_33", 1794700980, "ch_own_33", 1000, status="failed"),
            ],
        ),
    )
    with engine.connect() as conn:
        page = stripe_reads.read(company_ctx(conn), "refunds", CURSOR, DAY, NOTHING_WATCHED)
    (found,) = page.findings
    assert (found.kind, found.object_id, found.charge_id) == ("refund", "re_own_31", "ch_own_31")
    assert (found.amount, found.currency, found.invoice, found.fee) == (Decimal("135.00"), "USD", None, None)
    assert found.occurred_on == date(2026, 11, 15)
    assert page.seen == {"refunds": 3}
    # The pending refund holds the cursor, though a newer refund was read after it.
    assert page.cursor == "1794700920"

    store(
        HOST,
        "GET-v1-refunds-gte-1794700920-n2.json",
        shapes.listing(
            "/v1/refunds",
            [
                shapes.refund("re_own_32", 1794700920, "ch_own_32", 4000),
                shapes.refund("re_own_33", 1794700980, "ch_own_33", 1000, status="failed"),
            ],
        ),
    )
    with engine.connect() as conn:
        later = stripe_reads.read(company_ctx(conn), "refunds", page.cursor, DAY, NOTHING_WATCHED)
    (succeeded,) = later.findings
    assert (succeeded.object_id, succeeded.charge_id, succeeded.amount) == ("re_own_32", "ch_own_32",
                                                                           Decimal("40.00"))
    assert later.cursor == "1794700980"
    assert [call["tag"] for call in fake_call.impl.calls] == ["gte-1794700800", "gte-1794700920"]


def test_a_lost_dispute_of_an_unwatched_charge_gives_nothing(engine, fake_call, store, shapes):
    store(
        HOST,
        "GET-v1-disputes-gte-1794700800-n1.json",
        shapes.listing(
            "/v1/disputes",
            [shapes.dispute("du_own_31", 1794700860, "ch_own_31", 13500, status="lost", fee=1500)],
        ),
    )
    with engine.connect() as conn:
        page = stripe_reads.read(company_ctx(conn), "disputes", CURSOR, DAY, NOTHING_WATCHED)
    assert page.findings == ()
    assert page.seen == {"disputes": 1}
    assert page.cursor == "1794700860"

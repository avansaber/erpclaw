"""Sessions: paid findings, cursor, paging and shapes."""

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


def _watch(*invoices):
    return Watch(invoices=tuple(invoices), charges=())


def test_paid_session_gives_finding(engine, fake_call, store, shapes):
    store(
        HOST,
        "GET-v1-checkout-sessions-gte-1794700800-n1.json",
        shapes.listing(
            "/v1/checkout/sessions",
            [shapes.session("cs_own_11", 1794700860, "INV-2026-00901", 20000, charge="ch_own_11", fee=500)],
        ),
    )
    before = picture(engine)
    with engine.connect() as conn:
        page = stripe_reads.read(company_ctx(conn), "sessions", CURSOR, DAY, _watch("INV-2026-00901"))
    assert changed(before, picture(engine)) == {}
    assert page.seen == {"sessions": 1}
    assert page.cursor == "1794700860"
    assert page.balance is None
    assert page.link_updates == ()
    assert len(page.findings) == 1
    found = page.findings[0]
    assert found.kind == "paid"
    assert found.object_id == "cs_own_11"
    assert found.charge_id == "ch_own_11"
    assert found.invoice == "INV-2026-00901"
    assert found.currency == "USD"
    assert found.amount == Decimal("200.00")
    assert found.fee == Decimal("5.00")
    assert found.occurred_on == date(2026, 11, 15)
    assert found.arrival_on is None
    (call,) = fake_call.impl.calls
    assert call["url"] == "https://api.stripe.com/v1/checkout/sessions"
    assert call["params"]["limit"] == 100
    assert call["params"]["created[gte]"] == 1794700800
    assert "expand[]" in call["params"]
    assert call["tag"] == "gte-1794700800"


def test_unpaid_and_unwatched_count_but_give_nothing(engine, fake_call, store, shapes):
    store(
        HOST,
        "GET-v1-checkout-sessions-gte-1794700800-n1.json",
        shapes.listing(
            "/v1/checkout/sessions",
            [
                shapes.session("cs_own_21", 1794700860, "INV-2026-00901", 20000, charge="ch_own_21", fee=500),
                shapes.session("cs_own_22", 1794700920, "INV-2026-00999", 9000, charge="ch_own_22", fee=300),
                shapes.session("cs_own_23", 1794701040, "INV-2026-00901", 24000, paid=False),
            ],
        ),
    )
    with engine.connect() as conn:
        page = stripe_reads.read(company_ctx(conn), "sessions", CURSOR, DAY, _watch("INV-2026-00901"))
    assert [f.object_id for f in page.findings] == ["cs_own_21"]
    assert page.seen == {"sessions": 3}
    assert page.cursor == "1794701040"


def test_two_pages_share_one_tag(engine, fake_call, store, shapes):
    store(
        HOST,
        "GET-v1-checkout-sessions-gte-1794700800-n1.json",
        shapes.listing(
            "/v1/checkout/sessions",
            [shapes.session("cs_own_31", 1794700860, "INV-2026-00901", 20000, charge="ch_own_31", fee=500)],
            has_more=True,
        ),
    )
    store(
        HOST,
        "GET-v1-checkout-sessions-gte-1794700800-n2.json",
        shapes.listing(
            "/v1/checkout/sessions",
            [shapes.session("cs_own_32", 1794700920, "INV-2026-00901", 9000, charge="ch_own_32", fee=300)],
        ),
    )
    with engine.connect() as conn:
        page = stripe_reads.read(company_ctx(conn), "sessions", CURSOR, DAY, _watch("INV-2026-00901"))
    assert [f.object_id for f in page.findings] == ["cs_own_31", "cs_own_32"]
    assert page.seen == {"sessions": 2}
    assert page.cursor == "1794700920"
    first, second = fake_call.impl.calls
    assert first["tag"] == second["tag"] == "gte-1794700800"
    assert "starting_after" not in first["params"]
    assert second["params"]["starting_after"] == "cs_own_31"


def test_jpy_has_no_minor_unit(engine, fake_call, store, shapes):
    store(
        HOST,
        "GET-v1-checkout-sessions-gte-1794700800-n1.json",
        shapes.listing(
            "/v1/checkout/sessions",
            [shapes.session("cs_own_41", 1794700860, "INV-2026-00901", 5000, "jpy", charge="ch_own_41", fee=150)],
        ),
    )
    with engine.connect() as conn:
        page = stripe_reads.read(company_ctx(conn), "sessions", CURSOR, DAY, _watch("INV-2026-00901"))
    (found,) = page.findings
    assert found.currency == "JPY"
    assert found.amount == Decimal("5000")
    assert found.fee == Decimal("150")


def test_latest_charge_shape(engine, fake_call, store, shapes):
    session = shapes.session("cs_own_51", 1794700860, "INV-2026-00901", 20000, charge="ch_own_51", fee=500)
    session["payment_intent"] = {
        "id": "pi_own_51",
        "object": "payment_intent",
        "latest_charge": {
            "id": "ch_own_51",
            "object": "charge",
            "balance_transaction": {"id": "txn_own_51", "fee": 500},
        },
    }
    store(HOST, "GET-v1-checkout-sessions-gte-1794700800-n1.json", shapes.listing("/v1/checkout/sessions", [session]))
    with engine.connect() as conn:
        page = stripe_reads.read(company_ctx(conn), "sessions", CURSOR, DAY, _watch("INV-2026-00901"))
    (found,) = page.findings
    assert found.charge_id == "ch_own_51"
    assert found.fee == Decimal("5.00")


def test_paid_session_without_charge_info_is_bad(engine, fake_call, store, shapes):
    session = shapes.session("cs_own_61", 1794700860, "INV-2026-00901", 20000, charge="ch_own_61", fee=500)
    del session["payment_intent"]
    store(HOST, "GET-v1-checkout-sessions-gte-1794700800-n1.json", shapes.listing("/v1/checkout/sessions", [session]))
    with engine.connect() as conn:
        with pytest.raises(Refusal) as got:
            stripe_reads.read(company_ctx(conn), "sessions", CURSOR, DAY, _watch("INV-2026-00901"))
    assert got.value.code == "provider_answer_bad"


def test_empty_sessions_keep_cursor(engine, fake_call, store, shapes):
    store(HOST, "GET-v1-checkout-sessions-gte-1794700800-n1.json", shapes.listing("/v1/checkout/sessions", []))
    with engine.connect() as conn:
        page = stripe_reads.read(company_ctx(conn), "sessions", CURSOR, DAY, _watch("INV-2026-00901"))
    assert page.findings == ()
    assert page.seen == {"sessions": 0}
    assert page.cursor == CURSOR

"""The staged results: the gate read, the daily service, and the
clearing check.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from payments_poll_support import (INVOICE, TODAY, balance_page, check, day_start, ensure_on,
                     listed, owner, plant_finding, plant_link, plant_setting,
                     session, write_replies)


@pytest.fixture
def books(engine, monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    ensure_on(engine)
    return engine


def _results(engine, who, fields):
    from erpclaw_core import door

    return door.act(engine, "list_provider_results", fields, who)


def _due(engine, day=None):
    from erpclaw_core.common import company_ctx
    from erpclaw_core.plugins import REGISTRY
    from erpclaw_payments.staged import DueWorkIn

    service = REGISTRY.services["payments.due_work"]
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        return service.fn(ctx, DueWorkIn.model_validate(
            {"date": day.isoformat()} if day else {}))


def test_gate_lists_staged_and_counts_what_a_card_could_post(books, monkeypatch):
    # A payout counts once it is final: the day after the 5th business day after its arrival. This test's past payout
    # arrived on the books' day before that rule; it arrives on 6 Nov now, final from 14 Nov.
    plant_finding(books, object_id="cs_1", kind="paid")
    plant_finding(books, object_id="re_1", kind="refund", charge_id="ch_1")
    plant_finding(books, object_id="du_1", kind="dispute_opened", charge_id="ch_1")
    plant_finding(books, object_id="po_past", kind="payout", charge_id=None,
                  invoice=None, amount="200.00", fee=None, arrival_on="2026-11-06")
    plant_finding(books, object_id="po_next", kind="payout", charge_id=None,
                  invoice=None, amount="360.61", fee=None, arrival_on="2026-11-22")
    plant_finding(books, object_id="cs_old", kind="paid", state="posted")
    out = _results(books, owner(books), {})
    assert out["kind"] == "read", out
    assert out["data"]["count"] == 3
    rows = sorted(out["data"]["results"], key=lambda row: (row["kind"], row["amount"]))
    assert [(row["kind"], row["invoice"], row["amount"], row["currency"], row["arrival"])
            for row in rows] == [
        ("dispute_opened", INVOICE, "135.00", "USD", None),
        ("paid", INVOICE, "135.00", "USD", None),
        ("payout", None, "200.00", "USD", "2026-11-06"),
        ("payout", None, "360.61", "USD", "2026-11-22"),
        ("refund", INVOICE, "135.00", "USD", None),
    ]
    assert [row["provider"] for row in rows] == ["stripe"] * 5
    assert {"what": "payout", "of": "2026-11-22", "value": "360.61",
            "currency": "USD"} in out["amounts"]


def test_gate_filters_by_provider(books, monkeypatch):
    plant_finding(books, object_id="cs_1", kind="paid")
    out = _results(books, owner(books), {"provider": "paypal"})
    assert out["kind"] == "read", out
    assert out["data"] == {"results": [], "count": 0}
    out = _results(books, owner(books), {"provider": "stripe"})
    assert out["data"]["count"] == 1


def test_due_work_counts_results_and_links(books, monkeypatch):
    assert _due(books) == {"count": 0, "summary": "No payment results to post."}
    plant_finding(books, object_id="cs_1", kind="paid")
    assert _due(books) == {"count": 1, "summary": "1 payment result to post."}
    plant_finding(books, object_id="re_1", kind="refund", charge_id="ch_1")
    plant_finding(books, object_id="du_1", kind="dispute_opened", charge_id="ch_1")
    plant_finding(books, object_id="po_next", kind="payout", charge_id=None,
                  invoice=None, arrival_on="2026-11-22")
    assert _due(books) == {"count": 2, "summary": "2 payment results to post."}
    plant_link(books, invoice=INVOICE)
    assert _due(books) == {"count": 3,
                           "summary": "2 payment results to post, 1 pay link to confirm."}
    # The payout arrives on Sunday 22 Nov; Stripe can fail it through Friday 27 Nov, so it counts from Saturday 28 Nov
    # (it counted from its arrival day before that rule).
    assert _due(books, date(2026, 11, 27))["count"] == 3
    assert _due(books, date(2026, 11, 28))["count"] == 4


def test_due_work_answers_with_outside_calls_closed(books, monkeypatch):
    from erpclaw_core import outside_runs
    from erpclaw_core.common import company_ctx
    from erpclaw_core.plugins import REGISTRY
    from erpclaw_payments.staged import DueWorkIn

    plant_finding(books, object_id="cs_1", kind="paid")
    service = REGISTRY.services["payments.due_work"]
    with books.connect() as conn:
        ctx = company_ctx(conn)
        with outside_runs.closed():
            answered = service.fn(ctx, DueWorkIn.model_validate({}))
    assert answered == {"count": 1, "summary": "1 payment result to post."}


def test_clearing_checks_books_against_provider(books, monkeypatch, tmp_path):
    from erpclaw_core import models as m

    plant_setting(books, "stripe", clearing="1100")
    plant_link(books, invoice=INVOICE, state="made", provider_link_id="plink_1",
               url=f"https://buy.stripe.com/test_{INVOICE}")
    start = day_start()
    write_replies(tmp_path, monkeypatch, {
        f"GET-v1-checkout-sessions-gte-{start}-n1": listed(
            [session("cs_1", start + 60, INVOICE)]),
        f"GET-v1-refunds-gte-{start}-n1": listed([]),
        f"GET-v1-disputes-gte-{start}-n1": listed([]),
        f"GET-v1-payouts-gte-{start}-n1": listed([]),
        f"GET-v1-balance-asof-{start}-n1": balance_page((33409, "usd")),
    })
    out = check(books, owner(books), {"provider": "stripe"})
    assert out["kind"] == "read", out
    with books.connect() as conn:
        account = conn.execute(select(m.account.c.id).where(
            m.account.c.number == "1100")).scalar_one()
        total = Decimal(0)
        for currency, debit, credit in conn.execute(select(
                m.ledger_entry.c.currency, m.ledger_entry.c.debit,
                m.ledger_entry.c.credit).where(
                    m.ledger_entry.c.account_id == account,
                    m.ledger_entry.c.currency == "USD")).all():
            total += Decimal(debit) - Decimal(credit)
    held = out["data"]["clearing"]["USD"]
    assert held["provider"] == "334.09"
    assert held["books"] == format(total, ".2f")
    assert held["difference"] == format(total - Decimal("334.09"), ".2f")


def test_clearing_is_zero_on_a_fresh_account(books, monkeypatch, tmp_path):
    from erpclaw_core import door

    who = owner(books)
    card = door.act(books, "add_account",
                    {"name": "Stripe Clearing", "parent": "1000", "number": "1195"}, who)
    assert card["kind"] == "card", card
    posted = door.approve(books, card["card_id"], card["digest"], who)
    assert posted["kind"] == "posted", posted
    plant_setting(books, "stripe", clearing="1195")
    plant_link(books, invoice=INVOICE, state="made", provider_link_id="plink_1",
               url=f"https://buy.stripe.com/test_{INVOICE}")
    start = day_start()
    write_replies(tmp_path, monkeypatch, {
        f"GET-v1-checkout-sessions-gte-{start}-n1": listed(
            [session("cs_1", start + 60, INVOICE)]),
        f"GET-v1-refunds-gte-{start}-n1": listed([]),
        f"GET-v1-disputes-gte-{start}-n1": listed([]),
        f"GET-v1-payouts-gte-{start}-n1": listed([]),
        f"GET-v1-balance-asof-{start}-n1": balance_page((33409, "usd")),
    })
    out = check(books, owner(books), {"provider": "stripe"})
    assert out["kind"] == "read", out
    assert out["data"]["clearing"] == {
        "USD": {"books": "0.00", "provider": "334.09", "difference": "-334.09"}}

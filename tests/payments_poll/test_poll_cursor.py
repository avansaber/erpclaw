"""Cursors, the first cursor, the run's limits, and a refused key.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from payments_poll_support import (INVOICE, TODAY, balance_page, check, day_start, dispute, ensure_on,
                     get_findings, get_states, link, listed, owner, payout, plant_finding,
                     plant_link, refund, session, write_replies)


@pytest.fixture
def books(engine, monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    ensure_on(engine)
    return engine


def test_completed_reads_save_cursors_and_balance(books, monkeypatch, tmp_path):
    plant_link(books, invoice=INVOICE, state="made", provider_link_id="plink_1",
               url=f"https://buy.stripe.com/test_{INVOICE}")
    plant_finding(books, object_id="cs_r", charge_id="ch_r")
    plant_finding(books, object_id="cs_d", charge_id="ch_d")
    start = day_start()
    write_replies(tmp_path, monkeypatch, {
        f"GET-v1-checkout-sessions-gte-{start}-n1": listed(
            [session("cs_1", start + 60, INVOICE)]),
        f"GET-v1-refunds-gte-{start}-n1": listed(
            [refund("re_1", start + 120, "ch_r")]),
        f"GET-v1-disputes-gte-{start}-n1": listed(
            [dispute("du_1", start + 300, "ch_d")]),
        f"GET-v1-payouts-gte-{start}-n1": listed(
            [payout("po_1", start + 400, 36061, start)]),
        f"GET-v1-balance-asof-{start}-n1": balance_page((33409, "usd")),
    })
    out = check(books, owner(books), {"provider": "stripe"})
    assert out["kind"] == "read", out
    assert out["data"]["staged"] == 4
    states = get_states(books)
    assert states["sessions"]["cursor"] == str(start + 60)
    assert states["refunds"]["cursor"] == str(start + 120)
    assert states["disputes"]["cursor"] == str(start + 300)
    assert states["payouts"]["cursor"] == str(start + 400)
    assert all(states[name]["complete_at"] is not None for name in
               ("sessions", "refunds", "disputes", "payouts", "balance"))
    assert states["balance"]["balance_json"] == '{"USD": "334.09"}'


def test_first_cursor_is_the_earliest_link_day(books, monkeypatch, tmp_path):
    early = datetime(2026, 11, 10, tzinfo=timezone.utc)
    plant_link(books, invoice=INVOICE, created_at=early)
    plant_link(books, invoice="INV-2026-00006")
    start = day_start()
    first = int(early.timestamp())
    assert first < start
    write_replies(tmp_path, monkeypatch, {
        "GET-v1-payment-links-n1": listed(
            [link("plink_1", INVOICE), link("plink_2", "INV-2026-00006")]),
        f"GET-v1-checkout-sessions-gte-{first}-n1": listed([]),
        f"GET-v1-refunds-gte-{first}-n1": listed([]),
        f"GET-v1-disputes-gte-{first}-n1": listed([]),
        f"GET-v1-payouts-gte-{first}-n1": listed([]),
        f"GET-v1-balance-asof-{start}-n1": balance_page((0, "usd")),
    })
    out = check(books, owner(books), {"provider": "stripe"})
    assert out["kind"] == "read", out
    states = get_states(books)
    assert states["sessions"]["cursor"] == str(first)


def _run_with_budget(engine, calls: int):
    """Run the check directly under a small outside-call budget."""
    from erpclaw_core import outside, outside_runs
    from erpclaw_core.common import company_ctx
    from erpclaw_payments.poll import CHECK_CONTRACT, CheckInput

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        with outside_runs.budget("payments", "asked", calls, 120):
            with outside.for_books(conn):
                return CHECK_CONTRACT.run(ctx, CheckInput.model_validate({}))


def test_small_budget_names_the_rest_and_next_run_goes_on(books, monkeypatch, tmp_path):
    plant_link(books, invoice=INVOICE)
    start = day_start()
    write_replies(tmp_path, monkeypatch, {
        "GET-v1-payment-links-n1": listed([link("plink_1", INVOICE)]),
        f"GET-v1-checkout-sessions-gte-{start}-n1": listed(
            [session("cs_1", start + 60, INVOICE, charge="ch_1")]),
        f"GET-v1-refunds-gte-{start}-n1": listed([]),
        f"GET-v1-checkout-sessions-gte-{start + 60}-n2": listed([]),
        f"GET-v1-refunds-gte-{start}-n2": listed(
            [refund("re_1", start + 120, "ch_1")]),
        f"GET-v1-disputes-gte-{start}-n1": listed(
            [dispute("du_1", start + 300, "ch_1")]),
        f"GET-v1-payouts-gte-{start}-n1": listed(
            [payout("po_1", start + 400, 36061, start)]),
        f"GET-v1-balance-asof-{start}-n1": balance_page((100, "usd")),
    })
    short = _run_with_budget(books, 3)
    assert short.data["providers"][0]["incomplete"] == ["disputes", "payouts", "balance"]
    assert short.data["providers"][0]["error"] == ""
    assert short.data["staged"] == 1
    states = get_states(books)
    assert states["sessions"]["cursor"] == str(start + 60)
    assert "disputes" not in states
    full = check(books, owner(books), {"provider": "stripe"})
    assert full["kind"] == "read", full
    assert full["data"]["staged"] == 3
    assert full["data"]["incomplete"] == []
    assert [entry["kind"] for entry in full["data"]["findings"]] == [
        "refund", "dispute_opened", "payout"]


def test_refused_key_ends_the_provider_with_its_words(books, monkeypatch, tmp_path):
    from erpclaw_core.common import Refusal

    def refused(ctx, resource, cursor, today_start, watch):
        raise Refusal("made-up key words", "key_refused")

    monkeypatch.setattr("erpclaw_payments.stripe_reads.read", refused)
    write_replies(tmp_path, monkeypatch, {})
    out = check(books, owner(books), {"provider": "stripe"})
    assert out["kind"] == "read", out
    assert out["data"]["staged"] == 0
    assert out["data"]["incomplete"] == ["sessions", "refunds", "disputes", "payouts", "balance"]
    assert out["data"]["error"] == "made-up key words"


def test_rate_limit_ends_the_provider_with_its_words(books, monkeypatch, tmp_path):
    from erpclaw_core.common import Refusal

    def limited(ctx, resource, cursor, today_start, watch):
        raise Refusal("made-up limit words", "rate_limited")

    monkeypatch.setattr("erpclaw_payments.stripe_reads.read", limited)
    write_replies(tmp_path, monkeypatch, {})
    out = check(books, owner(books), {"provider": "stripe"})
    assert out["kind"] == "read", out
    assert out["data"]["staged"] == 0
    assert out["data"]["incomplete"] == ["sessions", "refunds", "disputes", "payouts", "balance"]
    assert out["data"]["error"] == "made-up limit words"


def test_check_with_no_setting_or_link_reads_empty(books, monkeypatch, tmp_path):
    start = day_start()
    write_replies(tmp_path, monkeypatch, {
        f"GET-v1-checkout-sessions-gte-{start}-n1": listed([]),
        f"GET-v1-refunds-gte-{start}-n1": listed([]),
        f"GET-v1-disputes-gte-{start}-n1": listed([]),
        f"GET-v1-payouts-gte-{start}-n1": listed([]),
        f"GET-v1-balance-asof-{start}-n1": balance_page((100, "usd")),
    })
    out = check(books, owner(books), {"provider": "stripe"})
    assert out["kind"] == "read", out
    assert out["data"]["staged"] == 0
    assert out["data"]["clearing"] == {}
    assert get_findings(books) == []

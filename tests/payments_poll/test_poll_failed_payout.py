"""A payout that fails or is canceled after staging closes and never posts.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from payments_poll_support import (TODAY, balance_page, check, day_start, ensure_on,
                     get_findings, get_states, listed, owner, payout,
                     write_replies)


@pytest.fixture
def books(engine, monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    ensure_on(engine)
    return engine


def _empty_n1(start):
    return {
        f"GET-v1-checkout-sessions-gte-{start}-n1": listed([]),
        f"GET-v1-refunds-gte-{start}-n1": listed([]),
        f"GET-v1-disputes-gte-{start}-n1": listed([]),
        f"GET-v1-balance-asof-{start}-n1": balance_page((0, "usd")),
    }


def _empty_n2(start):
    return {
        f"GET-v1-checkout-sessions-gte-{start}-n2": listed([]),
        f"GET-v1-refunds-gte-{start}-n2": listed([]),
        f"GET-v1-disputes-gte-{start}-n2": listed([]),
        f"GET-v1-balance-asof-{start}-n2": balance_page((0, "usd")),
    }


def test_pending_payout_keeps_the_payouts_cursor(books, monkeypatch, tmp_path):
    start = day_start()
    write_replies(tmp_path, monkeypatch, {
        **_empty_n1(start),
        f"GET-v1-payouts-gte-{start}-n1": listed(
            [payout("po_1", start + 120, 36061, start, status="pending"),
             payout("po_2", start + 180, 11622, start)]),
        **_empty_n2(start),
        f"GET-v1-payouts-gte-{start + 120}-n2": listed(
            [payout("po_1", start + 120, 36061, start, status="failed"),
             payout("po_2", start + 180, 11622, start)]),
    })
    who = owner(books)
    first = check(books, who, {"provider": "stripe"})
    assert first["kind"] == "read", first
    assert first["data"]["staged"] == 2, first
    assert get_states(books)["payouts"]["cursor"] == str(start + 120)
    second = check(books, who, {"provider": "stripe"})
    assert second["kind"] == "read", second
    assert second["data"]["staged"] == 0, second
    assert second["data"]["findings"] == []
    rows = {row["object_id"]: row for row in get_findings(books)}
    assert rows["po_1"]["state"] == "closed"
    assert rows["po_1"]["kind"] == "payout"
    assert rows["po_1"]["amount"] == Decimal("360.61")
    assert rows["po_1"]["arrival_on"] == date(2026, 11, 15)
    assert rows["po_2"]["state"] == "staged"
    assert get_states(books)["payouts"]["cursor"] == str(start + 180)


def test_still_pending_payout_stays_staged(books, monkeypatch, tmp_path):
    start = day_start()
    write_replies(tmp_path, monkeypatch, {
        **_empty_n1(start),
        f"GET-v1-payouts-gte-{start}-n1": listed(
            [payout("po_1", start + 120, 36061, start, status="pending"),
             payout("po_2", start + 180, 11622, start)]),
        **_empty_n2(start),
        f"GET-v1-payouts-gte-{start + 120}-n2": listed(
            [payout("po_1", start + 120, 36061, start, status="pending"),
             payout("po_2", start + 180, 11622, start)]),
    })
    who = owner(books)
    first = check(books, who, {"provider": "stripe"})
    assert first["data"]["staged"] == 2, first
    assert get_states(books)["payouts"]["cursor"] == str(start + 120)
    second = check(books, who, {"provider": "stripe"})
    assert second["kind"] == "read", second
    assert second["data"]["staged"] == 0, second
    rows = {row["object_id"]: row for row in get_findings(books)}
    assert rows["po_1"]["state"] == "staged"
    assert rows["po_1"]["kind"] == "payout"
    assert get_states(books)["payouts"]["cursor"] == str(start + 120)


def test_paid_payout_that_fails_before_arrival_closes(books, monkeypatch, tmp_path):
    from erpclaw_core import door

    start = day_start()
    later = start + 2 * 86400
    write_replies(tmp_path, monkeypatch, {
        **_empty_n1(start),
        f"GET-v1-payouts-gte-{start}-n1": listed(
            [payout("po_1", start + 120, 36061, later),
             payout("po_2", start + 180, 11622, start)]),
        **_empty_n2(start),
        f"GET-v1-payouts-gte-{start + 120}-n2": listed(
            [payout("po_1", start + 120, 36061, later, status="failed"),
             payout("po_2", start + 180, 11622, start)]),
    })
    who = owner(books)
    first = check(books, who, {"provider": "stripe"})
    assert first["data"]["staged"] == 2, first
    assert get_states(books)["payouts"]["cursor"] == str(start + 120)
    second = check(books, who, {"provider": "stripe"})
    assert second["kind"] == "read", second
    assert second["data"]["staged"] == 0, second
    rows = {row["object_id"]: row for row in get_findings(books)}
    assert rows["po_1"]["state"] == "closed"
    assert rows["po_2"]["state"] == "staged"
    out = door.act(books, "list_provider_results", {}, who)
    assert out["kind"] == "read", out
    assert [row["amount"] for row in out["data"]["results"]] == ["116.22"]


def test_payout_failed_on_first_read_stages_nothing(books, monkeypatch, tmp_path):
    start = day_start()
    write_replies(tmp_path, monkeypatch, {
        **_empty_n1(start),
        f"GET-v1-payouts-gte-{start}-n1": listed(
            [payout("po_9", start + 120, 36061, start, status="failed")]),
    })
    out = check(books, owner(books), {"provider": "stripe"})
    assert out["kind"] == "read", out
    assert out["data"]["staged"] == 0
    assert out["data"]["findings"] == []
    assert get_findings(books) == []
    assert get_states(books)["payouts"]["cursor"] == str(start + 120)

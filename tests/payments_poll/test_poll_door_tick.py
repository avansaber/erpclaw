"""The check through the door and in the daily tick.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from tests.support.books import changed, picture

from payments_poll_support import (INVOICE, TODAY, balance_page, check, day_start, ensure_on,
                     get_findings, link, listed, owner, plant_link, session,
                     write_replies)


@pytest.fixture
def books(engine, monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    ensure_on(engine)
    return engine


def test_door_answers_a_read_and_changes_only_state_tables(books, monkeypatch, tmp_path):
    plant_link(books, invoice=INVOICE)
    start = day_start()
    write_replies(tmp_path, monkeypatch, {
        "GET-v1-payment-links-n1": listed([link("plink_1", INVOICE)]),
        f"GET-v1-checkout-sessions-gte-{start}-n1": listed(
            [session("cs_1", start + 60, INVOICE)]),
        f"GET-v1-refunds-gte-{start}-n1": listed([]),
        f"GET-v1-disputes-gte-{start}-n1": listed([]),
        f"GET-v1-payouts-gte-{start}-n1": listed([]),
        f"GET-v1-balance-asof-{start}-n1": balance_page((13078, "usd")),
    })
    before = picture(books)
    out = check(books, owner(books), {"provider": "stripe"})
    assert out["kind"] == "read", out
    assert out["data"]["staged"] == 1
    assert set(changed(before, picture(books))) == {
        "pay_link", "pay_provider_state", "pay_finding"}


def _payments_count(engine, day=None):
    from erpclaw_books_server import due_work

    collected = due_work.collect(engine, day) if day else due_work.collect(engine)
    for part in collected["services"]:
        if part["service"] == "payments.due_work":
            return part["count"], part["summary"], collected["total"]
    return 0, "", collected["total"]


def test_tick_checks_before_the_reads_and_the_line_counts_it(books, monkeypatch, tmp_path):
    from erpclaw_books_server import due_work

    plant_link(books, invoice=INVOICE, state="made", provider_link_id="plink_1",
               url=f"https://buy.stripe.com/test_{INVOICE}")
    start = day_start()
    write_replies(tmp_path, monkeypatch, {
        f"GET-v1-checkout-sessions-gte-{start}-n1": listed(
            [session("cs_1", start + 60, INVOICE)]),
        f"GET-v1-refunds-gte-{start}-n1": listed([]),
        f"GET-v1-disputes-gte-{start}-n1": listed([]),
        f"GET-v1-payouts-gte-{start}-n1": listed([]),
        f"GET-v1-balance-asof-{start}-n1": balance_page((13078, "usd")),
    })
    assert _payments_count(books)[0] == 0
    settings = SimpleNamespace(due_hour=0, public_url="http://127.0.0.1:8001")
    notice = asyncio.run(due_work.run_tick(books, settings, due_work.DueWorkState()))
    assert len(get_findings(books)) == 1
    count, _, _ = _payments_count(books)
    assert count == 1
    assert notice is not None
    assert "1 payment result to post today" in notice["line"]

"""Settling unconfirmed pay links: made, failed, unconfirmed, and the
switch-off tried again.
"""
from __future__ import annotations

import os

import pytest

from payments_poll_support import (INVOICE, TODAY, balance_page, check, day_start, ensure_on, get_links,
                     link, listed, owner, plant_link, session, write_replies)


@pytest.fixture
def books(engine, monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    ensure_on(engine)
    return engine


def _quiet(start: int, num: int = 1, usd: int = 0) -> dict:
    """Empty resource pages with a zero balance."""
    return {
        f"GET-v1-checkout-sessions-gte-{start}-n{num}": listed([]),
        f"GET-v1-refunds-gte-{start}-n{num}": listed([]),
        f"GET-v1-disputes-gte-{start}-n{num}": listed([]),
        f"GET-v1-payouts-gte-{start}-n{num}": listed([]),
        f"GET-v1-balance-asof-{day_start()}-n{num}": balance_page((usd, "usd")),
    }


def test_unknown_link_with_one_live_match_is_made(books, monkeypatch, tmp_path):
    plant_link(books, invoice=INVOICE)
    start = day_start()
    write_replies(tmp_path, monkeypatch, {
        "GET-v1-payment-links-n1": listed([link("plink_1", INVOICE)]),
        **_quiet(start),
    })
    out = check(books, owner(books), {"provider": "stripe"})
    assert out["kind"] == "read", out
    assert out["data"]["staged"] == 0
    assert out["data"]["findings"] == []
    assert out["data"]["seen"] == {"sessions": 0, "refunds": 0, "disputes": 0, "payouts": 0}
    (row,) = get_links(books)
    assert row["state"] == "made"
    assert row["provider_link_id"] == "plink_1"
    assert row["url"] == f"https://buy.stripe.com/test_{INVOICE}"


def test_unknown_link_with_no_match_fails(books, monkeypatch, tmp_path):
    plant_link(books, invoice=INVOICE)
    start = day_start()
    write_replies(tmp_path, monkeypatch, {
        "GET-v1-payment-links-n1": listed([link("plink_9", "INV-2026-00009")]),
        **_quiet(start),
    })
    out = check(books, owner(books), {"provider": "stripe"})
    assert out["kind"] == "read", out
    (row,) = get_links(books)
    assert row["state"] == "failed"


def test_unknown_link_with_two_live_matches_stays_unknown(books, monkeypatch, tmp_path):
    plant_link(books, invoice=INVOICE)
    start = day_start()
    write_replies(tmp_path, monkeypatch, {
        "GET-v1-payment-links-n1": listed(
            [link("plink_1", INVOICE), link("plink_2", INVOICE)]),
        **_quiet(start),
    })
    out = check(books, owner(books), {"provider": "stripe"})
    assert out["kind"] == "read", out
    (row,) = get_links(books)
    assert row["state"] == "unknown"
    assert out["data"]["unsettled"] == [INVOICE]


def test_match_prefers_key_then_provider_id(books, monkeypatch, tmp_path):
    plant_link(books, invoice=INVOICE, key="key-1")
    plant_link(books, invoice="INV-2026-00006", key="key-2",
               provider_link_id="plink_2")
    start = day_start()
    write_replies(tmp_path, monkeypatch, {
        "GET-v1-payment-links-n1": listed([
            link("plink_1", "INV-2026-00099", key="key-1"),
            {"id": "plink_2", "object": "payment_link", "active": True,
             "currency": "usd", "metadata": {"erpclaw_invoice": "INV-2026-00099"},
             "url": "https://buy.stripe.com/test_other"},
        ]),
        **_quiet(start),
    })
    out = check(books, owner(books), {"provider": "stripe"})
    assert out["kind"] == "read", out
    rows = {row["invoice_number"]: row for row in get_links(books)}
    assert rows[INVOICE]["state"] == "made"
    assert rows[INVOICE]["provider_link_id"] == "plink_1"
    assert rows["INV-2026-00006"]["state"] == "made"
    assert rows["INV-2026-00006"]["provider_link_id"] == "plink_2"


def test_off_link_with_live_match_is_switched_off_again(books, monkeypatch, tmp_path):
    plant_link(books, invoice=INVOICE, state="off", provider_link_id="plink_1")
    start = day_start()
    write_replies(tmp_path, monkeypatch, {
        "GET-v1-payment-links-n1": listed([link("plink_1", INVOICE)]),
        "POST-v1-payment-links-plink-1-n1": {"id": "plink_1", "active": False},
        **_quiet(start),
    })
    out = check(books, owner(books), {"provider": "stripe"})
    assert out["kind"] == "read", out
    (row,) = get_links(books)
    assert row["state"] == "off"
    assert row["off_confirmed"] is True


def test_off_link_with_live_match_and_no_answer_stays_unconfirmed(books, monkeypatch, tmp_path):
    plant_link(books, invoice=INVOICE, state="off")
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
    out = check(books, owner(books), {"provider": "stripe"})
    assert out["kind"] == "read", out
    (row,) = get_links(books)
    assert row["state"] == "off"
    assert row["off_confirmed"] is False
    assert out["data"]["staged"] == 1
    assert out["data"]["findings"] == [
        {"kind": "paid", "invoice": INVOICE, "amount": "135.00", "currency": "USD"}]


def test_off_link_with_idle_match_is_confirmed_without_a_call(books, monkeypatch, tmp_path):
    plant_link(books, invoice=INVOICE, state="off", provider_link_id="plink_1")
    start = day_start()
    write_replies(tmp_path, monkeypatch, {
        "GET-v1-payment-links-n1": listed([link("plink_1", INVOICE, active=False)]),
        **_quiet(start),
    })
    out = check(books, owner(books), {"provider": "stripe"})
    assert out["kind"] == "read", out
    (row,) = get_links(books)
    assert row["off_confirmed"] is True


def test_off_link_with_missing_match_is_confirmed(books, monkeypatch, tmp_path):
    plant_link(books, invoice=INVOICE, state="off", provider_link_id="plink_1")
    start = day_start()
    write_replies(tmp_path, monkeypatch, {
        "GET-v1-payment-links-n1": listed([link("plink_9", "INV-2026-00009")]),
        **_quiet(start),
    })
    out = check(books, owner(books), {"provider": "stripe"})
    assert out["kind"] == "read", out
    (row,) = get_links(books)
    assert row["off_confirmed"] is True


def test_second_check_lists_no_links(books, monkeypatch, tmp_path):
    plant_link(books, invoice=INVOICE)
    start = day_start()
    folder = write_replies(tmp_path, monkeypatch, {
        "GET-v1-payment-links-n1": listed([link("plink_1", INVOICE)]),
        **_quiet(start),
        **_quiet(start, num=2),
    })
    first = check(books, owner(books), {"provider": "stripe"})
    assert first["kind"] == "read", first
    (before,) = get_links(books)
    assert before["state"] == "made"
    os.remove(f"{folder}/GET-v1-payment-links-n1.json")
    second = check(books, owner(books), {"provider": "stripe"})
    assert second["kind"] == "read", second
    assert second["data"]["staged"] == 0
    assert second["data"]["seen"] == {"sessions": 0, "refunds": 0, "disputes": 0, "payouts": 0}

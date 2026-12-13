"""A payout read as failed or canceled after staging closes and never posts; one read as failed after it posted
is reversed.
"""
from __future__ import annotations

import json
from datetime import date

import pytest
from sqlalchemy import select

from erpclaw_core import door

from erpclaw_payments import results as _results
from erpclaw_payments import tables as t

from results_support import (add_customer, add_item, books_amounts, figures,
                             ledger_lines, make_invoice, plant_finding,
                             plant_link, post_results, set_up_provider,
                             stage)  # noqa: F401

HOST = "api.stripe.com"
DAY = "2026-11-15"
START = 1794700800


def write_replies(tmp_path, monkeypatch, files: dict[str, object]) -> str:
    folder = tmp_path / "replay" / HOST
    folder.mkdir(parents=True, exist_ok=True)
    for name, body in files.items():
        (folder / f"{name}.json").write_text(json.dumps(body), encoding="utf-8")
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay"))
    return str(folder)


def listed(items: list) -> dict:
    return {"object": "list", "data": items, "has_more": False}


def payout(pid: str, created: int, amount: int, arrival: int,
           currency: str = "usd", status: str = "paid") -> dict:
    return {"id": pid, "object": "payout", "amount": amount, "arrival_date": arrival,
            "created": created, "currency": currency, "status": status}


def balance_page(*entries: tuple[int, str]) -> dict:
    return {"object": "balance",
            "available": [{"amount": minor, "currency": code} for minor, code in entries],
            "pending": []}


def _ready_paid(engine, owner, monkeypatch):
    add_customer(engine, owner, "Wayne Enterprises", monkeypatch)
    add_item(engine, owner, "Widget", "90.00", monkeypatch)
    number = make_invoice(engine, owner, "Wayne Enterprises", "90.00", monkeypatch)
    set_up_provider(engine, "stripe")
    link_id = plant_link(engine, "stripe", number, "Wayne Enterprises", "90.00")
    plant_finding(engine, "stripe", "paid", "cs_107", "90.00", charge="ch_107",
                  link_id=link_id, invoice=number, fee="2.91")
    return number


def _ready_bare(engine, owner, monkeypatch):
    add_customer(engine, owner, "Wayne Enterprises", monkeypatch)
    add_item(engine, owner, "Widget", "90.00", monkeypatch)
    make_invoice(engine, owner, "Wayne Enterprises", "90.00", monkeypatch)
    set_up_provider(engine, "stripe")


def _finding_by_object(engine, object_id: str) -> dict:
    with engine.connect() as conn:
        row = conn.execute(select(t.finding).where(
            t.finding.c.object_id == object_id)).mappings().one()
        return dict(row)


def _two_checks(engine, owner, status: str):
    first = door.act(engine, "check_payments", {"provider": "stripe"}, owner)
    assert first["kind"] == "read", first
    assert first["data"]["staged"] == 1, first
    assert first["data"]["findings"] == [
        {"kind": "payout", "invoice": None, "amount": "360.61", "currency": "USD"}], first
    second = door.act(engine, "check_payments", {"provider": "stripe"}, owner)
    assert second["kind"] == "read", second
    assert second["data"]["staged"] == 0, second
    assert second["data"]["findings"] == [], second
    return first, second


def _replies_for(status: str) -> dict:
    return {
        f"GET-v1-checkout-sessions-gte-{START}-n1": listed([]),
        f"GET-v1-refunds-gte-{START}-n1": listed([]),
        f"GET-v1-disputes-gte-{START}-n1": listed([]),
        f"GET-v1-payouts-gte-{START}-n1": listed(
            [payout("po_1", START + 120, 36061, START, status="pending")]),
        f"GET-v1-balance-asof-{START}-n1": balance_page((0, "usd")),
        f"GET-v1-checkout-sessions-gte-{START}-n2": listed([]),
        f"GET-v1-refunds-gte-{START}-n2": listed([]),
        f"GET-v1-disputes-gte-{START}-n2": listed([]),
        f"GET-v1-payouts-gte-{START + 120}-n2": listed(
            [payout("po_1", START + 120, 36061, START, status=status)]),
        f"GET-v1-balance-asof-{START}-n2": balance_page((0, "usd")),
    }


def _closed_payout_never_posts(engine, owner, monkeypatch, tmp_path, status: str):
    _ready_paid(engine, owner, monkeypatch)
    write_replies(tmp_path, monkeypatch, _replies_for(status))
    _two_checks(engine, owner, status)
    row = _finding_by_object(engine, "po_1")
    assert row["state"] == "closed"
    assert row["kind"] == "payout"
    listed_out = door.act(engine, "list_provider_results", {}, owner)
    assert listed_out["kind"] == "read", listed_out
    assert listed_out["data"]["count"] == 1, listed_out
    assert [entry["kind"] for entry in listed_out["data"]["results"]] == ["paid"]
    card, posted = post_results(engine, owner)
    assert "Payout" not in figures(card)
    assert "360.61" not in books_amounts(card)
    assert posted["data"] == {"posted": 1, "pending": []}
    assert ("1100", "debit", "360.61", None) not in ledger_lines(posted)


@pytest.mark.parametrize("status", ["failed", "canceled"])
def test_failed_payout_closes_and_never_posts(stage, monkeypatch, tmp_path, status):
    engine, owner = stage
    _closed_payout_never_posts(engine, owner, monkeypatch, tmp_path, status)


def test_canceled_payout_closes_and_never_posts(stage, monkeypatch, tmp_path):
    engine, owner = stage
    _closed_payout_never_posts(engine, owner, monkeypatch, tmp_path, "canceled")


def test_only_a_failed_payout_refuses_nothing_to_post(stage, monkeypatch, tmp_path):
    engine, owner = stage
    _ready_bare(engine, owner, monkeypatch)
    write_replies(tmp_path, monkeypatch, _replies_for("failed"))
    _two_checks(engine, owner, "failed")
    row = _finding_by_object(engine, "po_1")
    assert row["state"] == "closed"
    refused = door.act(engine, _results.NAME, {}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "nothing_to_post", refused
    assert refused["text"] == "There is nothing to post: no staged payment result can post today."


def test_payout_failed_after_posting_is_reversed(stage, monkeypatch, tmp_path):
    """A payout posts once Stripe can no longer fail it; one Stripe shows failed after it posted is staged again
    and the card reverses it, with words, from the bank back to clearing. This test pinned before that such a
    payout stayed posted with nothing reversed; it changed with the rule."""
    engine, owner = stage
    _ready_bare(engine, owner, monkeypatch)
    arrived = START - 9 * 86400  # Friday 6 Nov: final from 14 Nov
    write_replies(tmp_path, monkeypatch, {
        f"GET-v1-checkout-sessions-gte-{START}-n1": listed([]),
        f"GET-v1-refunds-gte-{START}-n1": listed([]),
        f"GET-v1-disputes-gte-{START}-n1": listed([]),
        f"GET-v1-payouts-gte-{START}-n1": listed(
            [payout("po_1", START + 120, 36061, arrived)]),
        f"GET-v1-balance-asof-{START}-n1": balance_page((0, "usd")),
        f"GET-v1-checkout-sessions-gte-{START}-n2": listed([]),
        f"GET-v1-refunds-gte-{START}-n2": listed([]),
        f"GET-v1-disputes-gte-{START}-n2": listed([]),
        f"GET-v1-payouts-gte-{START + 120}-n2": listed(
            [payout("po_1", START + 120, 36061, arrived, status="failed")]),
        f"GET-v1-balance-asof-{START}-n2": balance_page((0, "usd")),
    })
    first = door.act(engine, "check_payments", {"provider": "stripe"}, owner)
    assert first["kind"] == "read", first
    assert first["data"]["staged"] == 1, first
    card, posted = post_results(engine, owner)
    assert figures(card)["Payout"] == ["360.61"]
    row = _finding_by_object(engine, "po_1")
    assert row["state"] == "posted"
    sent = row["posted_ref"]
    assert sent.startswith("TR-"), row
    second = door.act(engine, "check_payments", {"provider": "stripe"}, owner)
    assert second["kind"] == "read", second
    assert second["data"]["findings"] == [
        {"kind": "payout_failed", "invoice": None, "amount": "360.61", "currency": "USD"}], second
    row = _finding_by_object(engine, "po_1")
    assert (row["kind"], row["state"], row["posted_ref"]) == ("payout_failed", "staged", sent)
    card, reversed_ = post_results(engine, owner)
    assert figures(card)["Payout failed"] == ["360.61"]
    assert sorted(ledger_lines(reversed_)) == [("1100", "credit", "360.61", None),
                                               ("1195", "debit", "360.61", None)]
    row = _finding_by_object(engine, "po_1")
    assert (row["kind"], row["state"]) == ("payout_failed", "posted")
    assert row["posted_ref"].startswith("TR-") and row["posted_ref"] != sent, row

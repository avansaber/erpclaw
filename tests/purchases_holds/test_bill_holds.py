"""Holding and releasing a supplier bill: the cards, the stored wait and words, and every refusal.

A hold flags the bill's open payable item and keeps the owner's words on the bill; the posting stays exactly as
it was. A release clears both. A draft, a cancelled bill and a bill with nothing open cannot be held; a bill that
is not waiting cannot be released; holding twice with the same release date is refused.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import approvals, door
from erpclaw_core import models as m
from erpclaw_core.common import Refusal
from erpclaw_core.contracts import moves_money
from erpclaw_core.money import to_decimal
from erpclaw_core.plugins import REGISTRY, load_plugins
from test_moves_money import approve_leaves_money

from hold_helpers import (SUPPLIER, bill, bill_item, card_figures, card_lines, dated, owing, read_bill, run,
                          supplier)
from scenarios import NO_MONEY_SCENARIOS


def propose(engine, contract, args):
    card = approvals.propose(engine, REGISTRY.contracts[contract], args)
    assert card.status == "card", (contract, card.status, card.text)
    return card


def refuses(code, action):
    with pytest.raises(Refusal) as found:
        action()
    assert found.value.code == code, (code, found.value.code, found.value.message)
    return found.value


def ledger_lines(engine):
    with engine.connect() as conn:
        return [(r["account_id"], r["debit"], r["credit"], r["party_id"]) for r in conn.execute(
            select(m.ledger_entry).order_by(m.ledger_entry.c.posting_id, m.ledger_entry.c.line_no)).mappings()]


def test_hold_card_holds_the_bill_and_keeps_the_posting(engine, dated):
    first, _ = owing(engine)
    before = ledger_lines(engine)
    card = propose(engine, "hold_bill", {"bill": first, "reason": "count looks short"})
    assert card.card["title"] == "Hold a bill"
    lines = card_lines(card.card)
    assert lines["Bill"] == first
    assert lines["Supplier"] == SUPPLIER
    assert lines["Outstanding"] == "180.00 USD"
    assert lines["Release date"] == "until released"
    assert lines["Reason"] == "count looks short"
    assert card_figures(card.card) == {"Outstanding": ["180.00"]}
    assert card.card["books"] == ["The posting stays; only payment waits."]
    assert card.card["warnings"] == []
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    assert out.data["number"] == first
    assert ledger_lines(engine) == before
    item = bill_item(engine, first)
    assert item["on_hold"] is True and item["hold_until"] is None
    assert to_decimal(item["outstanding"]) == to_decimal(item["amount"])
    assert read_bill(engine, first)["hold_reason"] == "count looks short"


def test_hold_with_a_release_date_stores_the_date(engine, dated):
    first, _ = owing(engine)
    card = propose(engine, "hold_bill", {"bill": first, "release_date": "2026-11-20"})
    assert card_lines(card.card)["Release date"] == "20 Nov 2026"
    assert "Reason" not in card_lines(card.card)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    item = bill_item(engine, first)
    assert item["on_hold"] is True and item["hold_until"].isoformat() == "2026-11-20"
    assert read_bill(engine, first)["hold_reason"] is None


def test_hold_with_a_past_release_date_warns_that_payment_may_take_it(engine, dated):
    first, _ = owing(engine)
    card = propose(engine, "hold_bill", {"bill": first, "release_date": "2026-11-14"})
    assert card.card["warnings"] == [f"{first} is not held from 14 Nov 2026 on; payment may take it."]
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    assert out.data["number"] == first


def test_hold_refuses_a_draft_a_cancelled_bill_and_a_bill_with_nothing_open(engine, dated):
    supplier(engine)
    draft = bill(engine, "100.00", submit=False)
    refused = refuses("bill_not_open", lambda: propose(engine, "hold_bill", {"bill": draft}))
    assert draft in refused.message and "draft" in refused.message
    gone = bill(engine, "100.00")
    run(engine, "cancel_bill", {"bill": gone})
    refused = refuses("bill_not_open", lambda: propose(engine, "hold_bill", {"bill": gone}))
    assert gone in refused.message and "cancelled" in refused.message
    cleared = bill(engine, "100.00")
    run(engine, "pay_supplier", {"supplier": SUPPLIER, "amount": "100.00", "pay_from": "1100",
                                "date": "2026-11-15"})
    refused = refuses("bill_not_open", lambda: propose(engine, "hold_bill", {"bill": cleared}))
    assert cleared in refused.message


def test_hold_twice_with_the_same_date_is_refused_a_new_date_is_taken(engine, dated):
    first, _ = owing(engine)
    run(engine, "hold_bill", {"bill": first})
    refused = refuses("already_held", lambda: propose(engine, "hold_bill", {"bill": first}))
    assert first in refused.message
    out = run(engine, "hold_bill", {"bill": first, "release_date": "2026-11-20"})
    assert out.status == "committed", (out.status, out.text)
    assert bill_item(engine, first)["hold_until"].isoformat() == "2026-11-20"
    refused = refuses("already_held", lambda: propose(engine, "hold_bill", {"bill": first,
                                                                            "release_date": "2026-11-20"}))
    assert "20 Nov 2026" in refused.message


def test_release_card_releases_the_bill_and_clears_the_words(engine, dated):
    first, second = owing(engine)
    run(engine, "hold_bill", {"bill": first, "reason": "count looks short"})
    before = ledger_lines(engine)
    card = propose(engine, "release_bill", {"bill": first})
    assert card.card["title"] == "Release a bill"
    lines = card_lines(card.card)
    assert (lines["Bill"], lines["Supplier"], lines["Outstanding"]) == (first, SUPPLIER, "180.00 USD")
    assert card_figures(card.card) == {"Outstanding": ["180.00"]}
    assert card.card["books"] == ["Payment may take this bill again."]
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    assert out.data["number"] == first
    assert ledger_lines(engine) == before
    item = bill_item(engine, first)
    assert item["on_hold"] is False and item["hold_until"] is None
    assert read_bill(engine, first)["hold_reason"] is None
    assert bill_item(engine, second)["on_hold"] is False


def test_release_refuses_a_bill_that_is_not_waiting(engine, dated):
    supplier(engine)
    draft = bill(engine, "100.00", submit=False)
    refused = refuses("bill_not_held", lambda: propose(engine, "release_bill", {"bill": draft}))
    assert draft in refused.message
    gone = bill(engine, "100.00")
    run(engine, "cancel_bill", {"bill": gone})
    refused = refuses("bill_not_held", lambda: propose(engine, "release_bill", {"bill": gone}))
    assert gone in refused.message
    open_bill = bill(engine, "100.00")
    refused = refuses("bill_not_held", lambda: propose(engine, "release_bill", {"bill": open_bill}))
    assert refused.message == f"{open_bill} is not on hold."
    run(engine, "hold_bill", {"bill": open_bill})
    run(engine, "release_bill", {"bill": open_bill})
    refuses("bill_not_held", lambda: propose(engine, "release_bill", {"bill": open_bill}))


@pytest.mark.parametrize("name", ["hold_bill", "release_bill"])
def test_each_card_moves_no_money(engine, dated, request, name):
    assert moves_money(REGISTRY.contracts[name]) is False
    args, words = NO_MONEY_SCENARIOS[name](request, engine)
    approve_leaves_money(engine, REGISTRY.contracts[name], args, words)


def test_both_tools_sit_in_the_purchases_area_after_the_bill_tools():
    load_plugins()
    manifest = REGISTRY.plugins["purchases"].manifest
    places = manifest.tool_areas
    bill_places = [places[name].place for name in
                   ("record_bill", "submit_bill", "cancel_bill", "delete_draft_bill", "list_bills")]
    for name in ("hold_bill", "release_bill"):
        assert places[name].area == "purchases", name
        assert places[name].place > max(bill_places), name
    assert places["hold_bill"].place < places["release_bill"].place
    from erpclaw_books_server import areas

    assert areas.area_of("hold_bill") == "purchases"
    assert areas.area_of("release_bill") == "purchases"

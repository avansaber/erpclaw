"""A payout posts as a transfer; a later one stays pending; another currency waits.

Through the door on made-up books: a payout that arrived and that Stripe can
no longer fail (`ARRIVED`) posts Dr bank / Cr clearing, to the provider's payout account or to the card's named bank
account. A payout that arrives later is pending, never posted. A payout in
another currency than the books is skipped, and alone refuses with the
payout account as its choice.
"""
from __future__ import annotations

from erpclaw_core import door

from erpclaw_payments import results as _results

from results_support import (ARRIVED, add_customer, add_item, books_amounts, figures, finding_row,
                             ledger_lines, make_invoice, plant_finding, plant_link, post_results,
                             set_up_provider, stage)  # noqa: F401


def _ready_paid(engine, owner, monkeypatch):
    add_customer(engine, owner, "Wayne Enterprises", monkeypatch)
    add_item(engine, owner, "Widget", "90.00", monkeypatch)
    number = make_invoice(engine, owner, "Wayne Enterprises", "90.00", monkeypatch)
    set_up_provider(engine, "stripe")
    link_id = plant_link(engine, "stripe", number, "Wayne Enterprises", "90.00")
    plant_finding(engine, "stripe", "paid", "cs_107", "90.00", charge="ch_107",
                  link_id=link_id, invoice=number, fee="2.91")
    return number


def test_payout_posts_to_the_payout_account(stage, monkeypatch):
    engine, owner = stage
    _ready_paid(engine, owner, monkeypatch)
    payout_id = plant_finding(engine, "stripe", "payout", "po_107", "360.61", arrival=ARRIVED)
    card, posted = post_results(engine, owner)
    assert figures(card)["Payout"] == ["360.61"]
    assert card["filled_in"] == [{"field": "payout_account", "value": "1100 Bank",
                                  "why": "payout_account",
                                  "text": "1100 Bank: the account this card's payouts go to."}]
    assert posted["data"] == {"posted": 2, "pending": []}
    assert ("1100", "debit", "360.61", None) in ledger_lines(posted)
    assert ("1195", "credit", "360.61", None) in ledger_lines(posted)
    row = finding_row(engine, payout_id)
    assert row["state"] == "posted"
    assert row["posted_ref"].startswith("TR-"), row


def test_payout_posts_to_the_named_bank_account(stage, monkeypatch):
    engine, owner = stage
    _ready_paid(engine, owner, monkeypatch)
    plant_finding(engine, "stripe", "payout", "po_122", "116.22", arrival=ARRIVED)
    card, posted = post_results(engine, owner, {"bank_account": "1110"})
    assert figures(card)["Payout"] == ["116.22"]
    assert card["filled_in"] == [{"field": "payout_account", "value": "1110 Savings 4421",
                                  "why": "payout_account",
                                  "text": "1110 Savings 4421: the account this card's payouts go to."}]
    assert ("1110", "debit", "116.22", None) in ledger_lines(posted)
    assert ("1195", "credit", "116.22", None) in ledger_lines(posted)
    assert posted["data"]["posted"] == 2


def test_payout_before_its_arrival_stays_pending(stage, monkeypatch):
    engine, owner = stage
    _ready_paid(engine, owner, monkeypatch)
    payout_id = plant_finding(engine, "stripe", "payout", "po_later", "200.00",
                              arrival="2026-11-30")
    card, posted = post_results(engine, owner)
    assert figures(card)["Payout arrives on 2026-11-30"] == ["200.00"]
    assert "200.00" not in books_amounts(card)
    assert posted["data"] == {"posted": 1, "pending": [{"arrival": "2026-11-30",
                                                        "amount": "200.00", "currency": "USD"}]}
    assert finding_row(engine, payout_id)["state"] == "staged"


def test_payout_in_another_currency_is_skipped(stage, monkeypatch):
    engine, owner = stage
    _ready_paid(engine, owner, monkeypatch)
    payout_id = plant_finding(engine, "stripe", "payout", "po_eur", "500.00", arrival=ARRIVED,
                              currency="EUR")
    card, posted = post_results(engine, owner)
    assert figures(card)["Skipped payout"] == ["500.00"]
    assert "500.00" not in books_amounts(card)
    assert posted["data"] == {"posted": 1, "pending": []}
    assert any("the stripe payout is in EUR, 1100 Bank is in USD; add a EUR bank account".lower()
               in warning.lower() for warning in card["warnings"]), card["warnings"]
    assert finding_row(engine, payout_id)["state"] == "staged"


def test_only_a_foreign_payout_refuses_with_the_payout_account(stage, monkeypatch):
    engine, owner = stage
    add_customer(engine, owner, "Wayne Enterprises", monkeypatch)
    set_up_provider(engine, "stripe")
    plant_finding(engine, "stripe", "payout", "po_eur2", "500.00", arrival=ARRIVED,
                  currency="EUR")
    refused = door.act(engine, _results.NAME, {}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "payout_currency_mismatch", refused
    assert [choice["label"] for choice in refused["choices"]] == ["1100 Bank"], refused
    assert "EUR" in refused["text"] and "USD" in refused["text"], refused

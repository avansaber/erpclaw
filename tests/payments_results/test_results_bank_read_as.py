"""A bank account named by some of its words is read as the account, and the card says so."""
from __future__ import annotations

from test_results_payout import ARRIVED, _ready_paid, figures, plant_finding, post_results, stage  # noqa: F401


def test_a_bank_account_read_from_words_has_the_note_on_the_card(stage, monkeypatch):
    engine, owner = stage
    _ready_paid(engine, owner, monkeypatch)
    plant_finding(engine, "stripe", "payout", "po_note", "116.22", arrival=ARRIVED)
    card, posted = post_results(engine, owner, {"bank_account": "savings"})
    assert figures(card)["Payout"] == ["116.22"]
    assert card["filled_in"] == [{"field": "payout_account", "value": "1110 Savings 4421", "why": "read_as",
                                  "text": "'savings' was read as 1110 Savings 4421."}]
    assert posted["data"]["posted"] == 2

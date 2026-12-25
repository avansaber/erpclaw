"""A staged refund reopens its invoice; a refund without its payment waits.

Through the door on made-up books: after the payment posts, the refund takes
the payment's share off the invoice again. A refund whose payment is not
posted yet stays staged with its own line while the rest of the card posts.
"""
from __future__ import annotations

from erpclaw_core import door

from erpclaw_payments import results as _results

from results_support import (add_customer, add_item, books_amounts, figures, finding_row,
                             invoice_row, ledger_lines, make_invoice, plant_finding, plant_link,
                             post_results, set_up_provider, stage)  # noqa: F401


def test_full_refund_reopens_the_invoice(stage, monkeypatch):
    engine, owner = stage
    add_customer(engine, owner, "Hooli", monkeypatch)
    add_item(engine, owner, "Widget", "45.00", monkeypatch)
    number = make_invoice(engine, owner, "Hooli", "135.00", monkeypatch)
    set_up_provider(engine, "stripe")
    link_id = plant_link(engine, "stripe", number, "Hooli", "135.00")
    plant_finding(engine, "stripe", "paid", "cs_104", "135.00", charge="ch_104",
                  link_id=link_id, invoice=number, fee="4.22")
    _, first = post_results(engine, owner)
    assert first["data"] == {"posted": 1, "pending": []}
    refund_id = plant_finding(engine, "stripe", "refund", "re_104", "135.00", charge="ch_104",
                              invoice=number)
    card, posted = post_results(engine, owner)
    assert figures(card)["Refund"] == ["135.00", "135.00"]
    assert sorted(books_amounts(card)) == ["135.00", "135.00"]
    assert posted["data"] == {"posted": 1, "pending": []}
    assert sorted(ledger_lines(posted)) == [("1195", "credit", "135.00", None),
                                            ("1200", "debit", "135.00", "Hooli")]
    row = finding_row(engine, refund_id)
    assert row["state"] == "posted", row
    invoice = invoice_row(engine, number)
    assert (invoice["status"], str(invoice["outstanding"])) == ("submitted", "135.00")


def test_refund_waits_for_its_payment(stage, monkeypatch):
    engine, owner = stage
    add_customer(engine, owner, "Hooli", monkeypatch)
    add_item(engine, owner, "Widget", "45.00", monkeypatch)
    number = make_invoice(engine, owner, "Hooli", "135.00", monkeypatch)
    set_up_provider(engine, "stripe")
    link_id = plant_link(engine, "stripe", number, "Hooli", "135.00")
    plant_finding(engine, "stripe", "paid", "cs_104b", "135.00", charge="ch_104b",
                  link_id=link_id, invoice=number, fee="4.22")
    waiting_id = plant_finding(engine, "stripe", "refund", "re_104b", "135.00", charge="ch_104b",
                               invoice=number)
    card, posted = post_results(engine, owner)
    assert posted["data"] == {"posted": 1, "pending": []}
    waits = [row for row in card["rows"] if row["label"] == "Refund"]
    assert len(waits) == 1, card["rows"]
    assert waits[0]["amounts"] == []
    assert "waits for its payment" in waits[0]["value"]
    assert finding_row(engine, waiting_id)["state"] == "staged"
    # Once the payment stands, the same refund posts on the next card.
    _, second = post_results(engine, owner)
    assert second["data"] == {"posted": 1, "pending": []}
    assert finding_row(engine, waiting_id)["state"] == "posted"
    assert invoice_row(engine, number)["status"] == "submitted"


def test_only_a_waiting_refund_refuses_nothing_to_post(stage, monkeypatch):
    engine, owner = stage
    add_customer(engine, owner, "Hooli", monkeypatch)
    add_item(engine, owner, "Widget", "45.00", monkeypatch)
    number = make_invoice(engine, owner, "Hooli", "135.00", monkeypatch)
    set_up_provider(engine, "stripe")
    plant_finding(engine, "stripe", "refund", "re_104c", "135.00", charge="ch_missing",
                  invoice=number)
    refused = door.act(engine, _results.NAME, {}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "nothing_to_post", refused

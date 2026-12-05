"""An opened dispute is a line only; a lost one posts the chargeback and its fee.

Through the door on made-up books: an opened dispute alone refuses, since it
posts nothing. A lost dispute posts Dr chargebacks / Cr clearing with the
dispute fee as a provider fee, and the invoice stays paid.
"""
from __future__ import annotations

from erpclaw_core import door

from erpclaw_payments import results as _results

from results_support import (add_customer, add_item, books_amounts, figures, finding_row,
                             invoice_row, ledger_lines, make_invoice, plant_finding, plant_link,
                             post_results, set_up_provider, stage)  # noqa: F401


def test_opened_dispute_alone_refuses_nothing_to_post(stage, monkeypatch):
    engine, owner = stage
    add_customer(engine, owner, "Pied Piper", monkeypatch)
    add_item(engine, owner, "Widget", "120.00", monkeypatch)
    number = make_invoice(engine, owner, "Pied Piper", "120.00", monkeypatch)
    set_up_provider(engine, "stripe")
    plant_finding(engine, "stripe", "dispute_opened", "dp_open", "120.00", charge="ch_106",
                  invoice=number)
    refused = door.act(engine, _results.NAME, {}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "nothing_to_post", refused
    assert refused["choices"] == []


def test_lost_dispute_posts_chargeback_and_fee(stage, monkeypatch):
    engine, owner = stage
    add_customer(engine, owner, "Pied Piper", monkeypatch)
    add_item(engine, owner, "Widget", "120.00", monkeypatch)
    number = make_invoice(engine, owner, "Pied Piper", "120.00", monkeypatch)
    set_up_provider(engine, "stripe")
    link_id = plant_link(engine, "stripe", number, "Pied Piper", "120.00")
    plant_finding(engine, "stripe", "paid", "cs_106", "120.00", charge="ch_106",
                  link_id=link_id, invoice=number, fee="3.78")
    post_results(engine, owner)
    lost_id = plant_finding(engine, "stripe", "dispute_lost", "dp_106", "120.00", charge="ch_106",
                            invoice=number, fee="15.00")
    card, posted = post_results(engine, owner)
    assert figures(card)["Chargeback"] == ["120.00"]
    assert figures(card)["Dispute fee"] == ["15.00"]
    assert sorted(books_amounts(card)) == ["120.00", "120.00", "15.00", "15.00"]
    assert posted["data"] == {"posted": 1, "pending": []}
    assert ledger_lines(posted) == [("6320", "debit", "120.00", None),
                                    ("1195", "credit", "120.00", None),
                                    ("6310", "debit", "15.00", None),
                                    ("1195", "credit", "15.00", None)]
    row = finding_row(engine, lost_id)
    assert (row["state"], row["posted_ref"]) == ("posted", lost_id)
    assert invoice_row(engine, number)["status"] == "paid"


def test_opened_dispute_is_a_line_beside_postings(stage, monkeypatch):
    engine, owner = stage
    add_customer(engine, owner, "Hooli", monkeypatch)
    add_item(engine, owner, "Widget", "45.00", monkeypatch)
    first = make_invoice(engine, owner, "Hooli", "135.00", monkeypatch)
    second = make_invoice(engine, owner, "Hooli", "90.00", monkeypatch)
    set_up_provider(engine, "stripe")
    link_id = plant_link(engine, "stripe", first, "Hooli", "135.00")
    plant_finding(engine, "stripe", "dispute_opened", "dp_open2", "90.00", charge="ch_90",
                  invoice=second)
    plant_finding(engine, "stripe", "paid", "cs_106b", "135.00", charge="ch_106b",
                  link_id=link_id, invoice=first, fee="4.22")
    card, posted = post_results(engine, owner)
    assert posted["data"] == {"posted": 1, "pending": []}
    opened = [row for row in card["rows"] if row["label"] == "Dispute opened"]
    assert len(opened) == 1, card["rows"]
    assert opened[0]["amounts"] == ["90.00"]
    assert second in opened[0]["value"]
    assert "nothing posts until it is decided" in opened[0]["value"]

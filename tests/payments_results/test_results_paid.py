"""A staged card payment posts to clearing with the provider's fee.

Through the door on made-up books: one staged payment posts Dr clearing /
Cr receivable with the customer, the fee posts Dr fee account / Cr clearing,
the invoice is paid, and the staged row carries the payment number. A payment
for a cancelled invoice posts on account, and the card says why.
"""
from __future__ import annotations

from results_support import (DAY, add_customer, add_item, books_amounts, figures, finding_row,
                             invoice_row, ledger_lines, make_invoice, plant_finding, plant_link,
                             post_results, set_up_provider, stage)  # noqa: F401

from erpclaw_core import door


def test_paid_posts_payment_and_fee(stage, monkeypatch):
    engine, owner = stage
    add_customer(engine, owner, "Hooli", monkeypatch)
    add_item(engine, owner, "Widget", "45.00", monkeypatch)
    number = make_invoice(engine, owner, "Hooli", "135.00", monkeypatch)
    set_up_provider(engine, "stripe")
    link_id = plant_link(engine, "stripe", number, "Hooli", "135.00")
    finding_id = plant_finding(engine, "stripe", "paid", "cs_100", "135.00", charge="ch_100",
                               link_id=link_id, invoice=number, fee="4.22")
    card, posted = post_results(engine, owner)
    assert card["title"] == "Post the provider results"
    assert figures(card)["Payment"] == ["135.00"]
    assert figures(card)["Applied to"] == ["135.00", "135.00"]
    assert figures(card)["Fee"] == ["4.22"]
    assert sorted(books_amounts(card)) == ["135.00", "135.00", "4.22", "4.22"]
    assert card["filled_in"] == []
    assert card["footer"].startswith("Nothing else posts.")
    assert posted["data"] == {"posted": 1, "pending": []}
    assert ledger_lines(posted) == [("1195", "debit", "135.00", None),
                                    ("1200", "credit", "135.00", "Hooli"),
                                    ("6310", "debit", "4.22", None),
                                    ("1195", "credit", "4.22", None)]
    row = finding_row(engine, finding_id)
    assert row["state"] == "posted"
    assert row["posted_ref"].startswith("PAY-"), row
    invoice = invoice_row(engine, number)
    assert (invoice["status"], str(invoice["outstanding"])) == ("paid", "0.00")


def test_paid_for_cancelled_invoice_posts_on_account(stage, monkeypatch):
    engine, owner = stage
    add_customer(engine, owner, "Pied Piper", monkeypatch)
    add_item(engine, owner, "Widget", "120.00", monkeypatch)
    number = make_invoice(engine, owner, "Pied Piper", "120.00", monkeypatch)
    card = door.act(engine, "cancel_invoice", {"invoice": number}, owner)
    assert card["kind"] == "card", card
    done = door.approve(engine, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    set_up_provider(engine, "stripe")
    link_id = plant_link(engine, "stripe", number, "Pied Piper", "120.00", state="off")
    finding_id = plant_finding(engine, "stripe", "paid", "cs_103", "120.00", charge="ch_103",
                               link_id=link_id, invoice=number, fee="3.78")
    card, posted = post_results(engine, owner)
    assert figures(card)["Payment on account"] == ["120.00"]
    assert "Applied to" not in figures(card)
    assert figures(card)["Fee"] == ["3.78"]
    assert card["warnings"] == [f"{number} is cancelled, so the payment of 120.00 stays as "
                                f"credit on Pied Piper"]
    assert posted["data"] == {"posted": 1, "pending": []}
    assert ledger_lines(posted) == [("1195", "debit", "120.00", None),
                                    ("1200", "credit", "120.00", "Pied Piper"),
                                    ("6310", "debit", "3.78", None),
                                    ("1195", "credit", "3.78", None)]
    row = finding_row(engine, finding_id)
    assert row["state"] == "posted"
    assert row["posted_ref"].startswith("PAY-"), row
    assert invoice_row(engine, number)["status"] == "cancelled"


def test_recategorizing_a_fee_line_is_refused(stage, monkeypatch):
    from sqlalchemy import select

    from erpclaw_core import models as m

    engine, owner = stage
    add_customer(engine, owner, "Hooli", monkeypatch)
    add_item(engine, owner, "Widget", "45.00", monkeypatch)
    number = make_invoice(engine, owner, "Hooli", "135.00", monkeypatch)
    set_up_provider(engine, "stripe")
    link_id = plant_link(engine, "stripe", number, "Hooli", "135.00")
    finding_id = plant_finding(engine, "stripe", "paid", "cs_recat", "135.00", charge="ch_recat",
                               link_id=link_id, invoice=number, fee="4.22")
    post_results(engine, owner)
    with engine.connect() as conn:
        seq = conn.execute(select(m.posting.c.seq).where(
            m.posting.c.voucher_type == "provider_fee", m.posting.c.voucher_id == finding_id)).scalar_one()
    refused = door.act(engine, "recategorize_transaction",
                       {"voucher": str(seq), "line": 1, "account": "6300"}, owner)
    assert refused["kind"] == "refusal", refused
    assert "a provider fee" in refused["text"], refused
    assert "record a journal entry that reverses it" in refused["text"], refused

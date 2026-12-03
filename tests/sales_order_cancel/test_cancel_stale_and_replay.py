"""A cancel agreed before a delivery, and the replay by key.

A delivery between the card and its approval refuses the approval with the delivery's number, and the order
keeps its delivery. The replay reads the stored outcome of the cancel's own card: another card's key, or a key
no card has, reads nothing.
"""
from __future__ import annotations

from erpclaw_core import approvals, door
from erpclaw_core.common import new_id
from erpclaw_sales import order_cancel as oc

from cancel_books import CANCEL, books, cancel_card, ctx_of, order_row, play, take_order  # noqa: F401


def test_a_delivery_between_card_and_approval_refuses_the_cancel(books, monkeypatch):
    eng, owner, _company = books
    number = take_order(eng, owner, monkeypatch, "Hooli", "Copper Wire", "2", "2026-11-20")
    card = door.act(eng, CANCEL, {"order": number}, owner)
    assert card["kind"] == "card", card
    play(eng, owner, "deliver_order", {"order": number, "items": [{"item": "Copper Wire", "quantity": "2"}]},
         monkeypatch)
    refused = door.approve(eng, card["card_id"], card["digest"], owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "order_delivered"
    assert "DN-2026-00001" in refused["text"]
    row = order_row(eng, number)
    assert (row["status"], row["cancelled_at"]) == ("delivered", None)


def test_replay_by_key_reads_the_stored_outcome(books, monkeypatch):
    eng, owner, company = books
    take_order(eng, owner, monkeypatch, "Acme Corporation", "Motor Housing Unit", "1", "2026-11-25")
    card = cancel_card(eng, company, "SO-2026-00001")
    done = approvals.approve(eng, card.approval_id, card.digest)
    assert done.status == "committed", done
    with eng.connect() as conn:
        again = oc.cancel_by_key(ctx_of(conn, company), card.operation_key)
    assert again is not None
    assert again.text == "Cancelled sales order SO-2026-00001 for Acme Corporation (120.00 USD)."
    assert again.data == {"number": "SO-2026-00001", "status": "cancelled"}
    assert [(a.what, a.of, a.value) for a in again.amounts] == [("total", "SO-2026-00001", "120.00")]


def test_replay_by_another_or_an_unknown_key_reads_nothing(books, monkeypatch):
    eng, owner, company = books
    take_order(eng, owner, monkeypatch, "Acme Corporation", "Motor Housing Unit", "1", "2026-11-25")
    order_key = order_row(eng, "SO-2026-00001")["operation_key"]
    with eng.connect() as conn:
        ctx = ctx_of(conn, company)
        assert oc.cancel_by_key(ctx, order_key) is None  # the create card's key is not a cancel's
        assert oc.cancel_by_key(ctx, new_id()) is None

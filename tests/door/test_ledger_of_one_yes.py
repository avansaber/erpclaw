"""The result of a Yes shows the postings of that Yes only, never those another person's Yes made at the same time."""
from __future__ import annotations

import pytest

from erpclaw_core import approvals, door

SMALL = {"customer": "Acme Corporation", "items": [{"item": "Hour", "quantity": "1"}]}
LARGE = {"customer": "Acme Corporation", "items": [{"item": "Hour", "quantity": "70"}]}


@pytest.fixture(autouse=True)
def _hour(engine):
    owner = door.person(engine)
    card = door.act(engine, "add_item", {"name": "Hour", "price": "100.00", "unit": "each", "kind": "service"}, owner)
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"


def _amounts(answer) -> list[str]:
    return [line["amount"] for post in answer["ledger"] for line in post["lines"] if line["side"] == "debit"]


def _while_approving(monkeypatch, other):
    """Run `other` (another person's whole Yes) after this Yes has looked up its card and before its commit."""
    real = approvals.approve
    state = {"busy": False, "other": None}

    def approve(*args, **kwargs):
        if not state["busy"]:
            state["busy"] = True
            try:
                state["other"] = other()
            finally:
                state["busy"] = False
        return real(*args, **kwargs)

    monkeypatch.setattr(approvals, "approve", approve)
    return state


def test_a_yes_shows_its_own_postings_not_those_of_another_yes_at_the_same_time(engine, monkeypatch):
    owner = door.person(engine)
    mine = door.act(engine, "create_invoice", dict(SMALL), owner, "mine")
    theirs = door.act(engine, "create_invoice", dict(LARGE), owner, "theirs")
    assert mine["kind"] == theirs["kind"] == "card"
    state = _while_approving(monkeypatch, lambda: door.approve(engine, theirs["card_id"], theirs["digest"], owner))
    answer = door.approve(engine, mine["card_id"], mine["digest"], owner)
    assert answer["kind"] == "posted", answer
    assert state["other"]["kind"] == "posted"
    assert len(answer["ledger"]) == 1
    assert len(state["other"]["ledger"]) == 1
    assert _amounts(answer) == ["100.00"] and _amounts(state["other"]) == ["7000.00"]
    assert answer["ledger"][0]["seq"] != state["other"]["ledger"][0]["seq"]


def test_a_yes_that_posts_nothing_shows_no_postings(engine, monkeypatch):
    owner = door.person(engine)
    posting = door.act(engine, "create_invoice", dict(LARGE), owner, "posting")
    quiet = door.act(engine, "add_customer", {"name": "Quiet Trading"}, owner, "quiet")
    assert quiet["kind"] == "card"
    _while_approving(monkeypatch, lambda: door.approve(engine, posting["card_id"], posting["digest"], owner))
    answer = door.approve(engine, quiet["card_id"], quiet["digest"], owner)
    assert answer["kind"] == "posted" and answer["ledger"] == []


def test_undo_then_the_same_invoice_again_each_shows_only_its_own_postings(engine, monkeypatch):
    owner = door.person(engine)
    first = door.approve(engine, *(lambda c: (c["card_id"], c["digest"]))(
        door.act(engine, "create_invoice", dict(SMALL), owner, "first")), owner)
    assert first["kind"] == "posted" and len(first["ledger"]) == 1
    number = first["data"]["number"]
    undo = door.act(engine, "cancel_invoice", {"invoice": number}, owner, "undo")
    assert undo["kind"] == "card", undo
    noise = door.act(engine, "create_invoice", dict(LARGE), owner, "noise")
    _while_approving(monkeypatch, lambda: door.approve(engine, noise["card_id"], noise["digest"], owner))
    undone = door.approve(engine, undo["card_id"], undo["digest"], owner)
    assert undone["kind"] == "posted", undone
    assert len(undone["ledger"]) == 1 and undone["ledger"][0]["voucher_type"].endswith(":reversal")
    again = door.act(engine, "create_invoice", dict(SMALL), owner, "again")
    posted = door.approve(engine, again["card_id"], again["digest"], owner)
    assert posted["kind"] == "posted" and len(posted["ledger"]) == 1
    assert _amounts(posted) == _amounts(first)

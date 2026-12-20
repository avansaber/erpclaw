"""Several waiting cards approved with one Yes, each on its own.

Priya (view, draft, approve and post) prepares invoices in two conversations;
the owner takes them from the waiting list and approves them together. Each
card is checked again through the one approval path, in its own transaction,
and each comes back with its own result, in the order given: posted, a fresh
card when it changed since it was shown, or its own refusal. One card's
refusal never stops or undoes another.
"""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from sqlalchemy import func, select

from erpclaw_core import administration, approvals, common, door
from erpclaw_core import models as m
from erpclaw_core.common import new_id, now
from conftest import IS_SQLITE_RUN
import pytest

PREPARER_RIGHTS = ["view", "draft", "approve", "post"]


def _books(engine):
    """The owner, Priya and the company; the owner adds Filling at 100.00 through a card."""
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        if IS_SQLITE_RUN:  # file books refuse a second person at creation; seed the row as setup
            pid = new_id()
            conn.execute(m.principal.insert().values(
                id=pid, name="Priya", kind="person", disabled=False, grants_version=1,
                token_sha256=None, created_at=now()))
            for perm in PREPARER_RIGHTS:
                conn.execute(m.principal_grant.insert().values(
                    principal_id=pid, company_id=cid, permission=perm))
        else:
            administration.add_principal(conn, "Priya", PREPARER_RIGHTS, [cid])
    owner = door.person(engine)
    card = door.act(engine, "add_item",
                    {"name": "Filling", "price": "100.00", "unit": "each", "kind": "service"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    return owner, door.person(engine, "Priya"), cid


def _invoice(engine, priya, customer: str, conversation: str) -> dict:
    card = door.act(engine, "create_invoice",
                    {"customer": customer, "items": [{"item": "Filling", "quantity": "1"}]},
                    priya, conversation)
    assert card["kind"] == "card", card
    return card


def _pairs(listed) -> list[tuple[str, str]]:
    return [(card["card_id"], card["digest"]) for card in listed]


def _status(engine, card_id: str) -> str:
    with engine.connect() as conn:
        return conn.execute(select(m.approval.c.status).where(m.approval.c.id == card_id)).scalar_one()


def _last_seq(engine) -> int:
    with engine.connect() as conn:
        return conn.execute(select(func.coalesce(func.max(m.posting.c.seq), 0))).scalar_one()


def _debits_since(engine, seq: int, account: str) -> tuple[int, Decimal]:
    """The postings after ``seq`` and the debits they make to one account."""
    post, entry, acc = m.posting, m.ledger_entry, m.account
    with engine.connect() as conn:
        count = conn.execute(select(func.count()).select_from(post).where(post.c.seq > seq)).scalar_one()
        debits = conn.execute(select(entry.c.functional_debit).join(
            post, post.c.id == entry.c.posting_id).join(acc, acc.c.id == entry.c.account_id).where(
            post.c.seq > seq, acc.c.number == account)).scalars().all()
    return count, sum((Decimal(value) for value in debits), Decimal("0"))


def _later(monkeypatch, minutes: int) -> None:
    """Move the clock the cards read forward."""
    real = common.now

    def moved():
        return real() + timedelta(minutes=minutes)

    monkeypatch.setattr(approvals, "now", moved)
    monkeypatch.setattr(common, "now", moved)


def _shape(posted: dict) -> dict:
    """A posted answer without what differs from one invoice to the next of the same content."""
    number = posted["data"]["number"]
    return {"keys": sorted(posted), "kind": posted["kind"], "action": posted["action"],
            "prepared_by": posted["prepared_by"], "approved_by": posted["approved_by"],
            "text": posted["text"].replace(number, "NUMBER"), "total": posted["data"]["total"],
            "amounts": [{**amount, "of": amount["of"].replace(number, "NUMBER")} for amount in posted["amounts"]],
            "lines": [[(line["account"], line["side"], line["amount"], line["party"]) for line in entry["lines"]]
                      for entry in posted["ledger"]]}


def test_several_cards_post_each_with_its_result(engine):
    """Test 1: two invoices of Priya's post with one Yes, each with its own card, action and number, and the
    ledger holds both (1200 debit 200.00 in all). Then a batch of one card posts exactly as a single Yes, and an
    empty batch is refused ``invalid_field`` with no posting."""
    owner, priya, _ = _books(engine)
    first = _invoice(engine, priya, "Acme Corporation", "conv-first")
    second = _invoice(engine, priya, "Wayne Enterprises", "conv-second")
    listed = door.waiting(engine, owner)
    assert [card["card_id"] for card in listed] == [first["card_id"], second["card_id"]]
    assert door.own_waiting(engine, owner) == []
    before = _last_seq(engine)

    answer = door.approve_batch(engine, _pairs(listed), owner)

    assert answer["kind"] == "batch"
    results = answer["results"]
    assert [result["kind"] for result in results] == ["posted", "posted"], results
    assert [result["card_id"] for result in results] == [first["card_id"], second["card_id"]]
    assert [result["action"] for result in results] == ["create_invoice", "create_invoice"]
    assert [result["prepared_by"] for result in results] == ["Priya", "Priya"]
    assert [result["approved_by"] for result in results] == ["owner", "owner"]
    numbers = [result["data"]["number"] for result in results]
    assert numbers[0] != numbers[1]
    assert all(number in result["text"] for number, result in zip(numbers, results))
    assert [result["data"]["total"] for result in results] == ["100.00", "100.00"]
    for result, customer in zip(results, ("Acme Corporation", "Wayne Enterprises")):
        [entry] = result["ledger"]
        assert ("1200", "debit", "100.00", customer) in [
            (line["account"], line["side"], line["amount"], line["party"]) for line in entry["lines"]]
    assert _debits_since(engine, before, "1200") == (2, Decimal("200.00"))
    assert [_status(engine, card["card_id"]) for card in (first, second)] == ["consumed", "consumed"]
    assert door.waiting(engine, owner) == []

    # A batch of one card posts exactly as a single Yes on a card of the same content. (Each card is made after
    # the one before it posted: a posting to Hooli changes a row of the next Hooli card's read set.)
    single = _invoice(engine, priya, "Hooli", "conv-single")
    said = door.approve(engine, single["card_id"], single["digest"], owner)
    alone = _invoice(engine, priya, "Hooli", "conv-alone")
    one = door.approve_batch(engine, [(alone["card_id"], alone["digest"])], owner)
    assert len(one["results"]) == 1
    [batched] = one["results"]
    assert said["kind"] == batched["kind"] == "posted"
    assert batched["card_id"] == alone["card_id"]
    assert _shape(batched) == _shape(said)

    # An empty batch is refused with the reused code and approves nothing.
    before = _last_seq(engine)
    empty = door.approve_batch(engine, [], owner)
    assert (empty["kind"], empty["code"], empty["field"]) == ("refusal", "invalid_field", "cards")
    assert empty["text"].startswith("cards: ")
    assert _debits_since(engine, before, "1200") == (0, Decimal("0"))


def test_a_changed_card_is_superseded_and_reported(engine):
    """Test 2: between the list and the Yes, the owner changes the second card's customer (a row of its read
    set). The first card posts; the second comes back as a fresh card that replaces it, and nothing of it posts
    until the fresh card is approved."""
    owner, priya, _ = _books(engine)
    first = _invoice(engine, priya, "Acme Corporation", "conv-first")
    second = _invoice(engine, priya, "Wayne Enterprises", "conv-second")
    listed = door.waiting(engine, owner)
    assert len(listed) == 2
    change = door.act(engine, "change_customer", {"customer": "Wayne Enterprises", "payment_days": 45}, owner)
    assert change["kind"] == "card", change
    assert door.approve(engine, change["card_id"], change["digest"], owner)["kind"] == "posted"
    before = _last_seq(engine)

    first_result, second_result = door.approve_batch(engine, _pairs(listed), owner)["results"]

    assert (first_result["kind"], first_result["card_id"]) == ("posted", first["card_id"])
    assert second_result["kind"] == "card", second_result
    assert second_result["replaces"] is True
    assert second_result["card_id"] != second["card_id"]
    assert second_result["action"] == "create_invoice"
    assert second_result["prepared_by"] == "Priya"
    assert second_result["fields"]["customer"] == "Wayne Enterprises"
    assert _status(engine, second["card_id"]) == "superseded"
    assert _status(engine, second_result["card_id"]) == "pending"
    assert _debits_since(engine, before, "1200") == (1, Decimal("100.00"))
    assert [card["card_id"] for card in door.waiting(engine, owner)] == [second_result["card_id"]]

    # The fresh card is the one that posts.
    [fresh] = door.approve_batch(engine, [(second_result["card_id"], second_result["digest"])], owner)["results"]
    assert (fresh["kind"], fresh["card_id"]) == ("posted", second_result["card_id"])
    assert _debits_since(engine, before, "1200") == (2, Decimal("200.00"))


def test_each_guard_refuses_per_card(engine, monkeypatch):
    """Test 3: an expired card (past its 10 minutes: Priya may approve her own cards, so none waits for another
    person and the short life holds), an unknown id and a live card in one batch. Each is answered on its own:
    expired, no card, posted; neither refusal blocks the live card after them."""
    owner, priya, _ = _books(engine)
    old = _invoice(engine, priya, "Acme Corporation", "conv-old")
    assert old["footer"].endswith("Valid 10 minutes. Rechecked before saving.")
    _later(monkeypatch, 11)
    live = _invoice(engine, priya, "Wayne Enterprises", "conv-live")
    before = _last_seq(engine)

    expired, unknown, posted = door.approve_batch(
        engine, [(old["card_id"], old["digest"]), ("no-such-card", "no-such-digest"),
                 (live["card_id"], live["digest"])], owner)["results"]

    assert (expired["kind"], expired["code"], expired["card_id"]) == ("refusal", "expired", old["card_id"])
    assert expired["text"] == approvals.expired_text(False)
    assert (unknown["kind"], unknown["code"], unknown["card_id"]) == ("refusal", "no_card", "no-such-card")
    assert unknown["text"] == "That approval card does not exist."
    assert (posted["kind"], posted["card_id"]) == ("posted", live["card_id"])
    assert _status(engine, old["card_id"]) == "expired"
    assert _debits_since(engine, before, "1200") == (1, Decimal("100.00"))


def test_a_card_refused_after_its_rights_changed(engine):
    """Test 4: between the list and the Yes the owner loses the approve right. Each card is refused on its own
    by the approval's own recheck of the approver, nothing posts, and both cards still wait; with the right
    given back and a fresh sign-in, the same batch posts both."""
    owner, priya, cid = _books(engine)
    first = _invoice(engine, priya, "Acme Corporation", "conv-first")
    second = _invoice(engine, priya, "Wayne Enterprises", "conv-second")
    listed = door.waiting(engine, owner)
    assert len(listed) == 2
    with engine.begin() as conn:
        administration.revoke(conn, "owner", ["approve"], cid)
    before = _last_seq(engine)
    try:
        refused = door.approve_batch(engine, _pairs(listed), owner)["results"]
    finally:
        with engine.begin() as conn:
            administration.grant(conn, "owner", ["approve"], cid)

    assert [(result["kind"], result["code"]) for result in refused] == [("refusal", "forbidden")] * 2
    assert [result["card_id"] for result in refused] == [first["card_id"], second["card_id"]]
    assert all(result["text"] == "Your permissions changed since you signed in; nothing was saved."
               for result in refused)
    assert _debits_since(engine, before, "1200") == (0, Decimal("0"))
    assert [_status(engine, card["card_id"]) for card in (first, second)] == ["pending", "pending"]

    owner = door.person(engine)
    again = door.approve_batch(engine, _pairs(listed), owner)["results"]
    assert [(result["kind"], result["card_id"]) for result in again] == [
        ("posted", first["card_id"]), ("posted", second["card_id"])]
    assert _debits_since(engine, before, "1200") == (2, Decimal("200.00"))

"""Who may withdraw a hosted-model consent through the door, and what the cards say.

Real books (no test or demo mark) with a live consent for the Anthropic route. The withdrawal is offered only to a
person who holds manage_secrets; anyone else is refused before a card is made. Approving it needs the same rights as
approving a consent, checked again when the card is answered. The right counts, not the name "owner": a second
person with the owner role may withdraw. The consent card says, in plain words, that the consent can be withdrawn;
the withdrawal card and its answer say what happens next and that nothing already sent comes back, with no tool id.
"""
from __future__ import annotations

from datetime import timezone

import pytest
from sqlalchemy import delete, select

from erpclaw_core import approvals, db, door
from erpclaw_core import models as m
from erpclaw_core.administration import add_principal
from erpclaw_core.db import DEMO_MARK, EVAL_MARK
from erpclaw_core.hosted_consent import TEXT, card_words, consent_matches_route, live_consent, route_for_request
from erpclaw_core.plugins import REGISTRY

TOOL = "withdraw_hosted_consent"
PICK = {"provider": "anthropic", "model": "claude-sonnet-5-5"}
ADDRESS = "models.example.test:443"
WITHDRAW_SENTENCE = (
    "On updated books, someone who can approve this consent can withdraw it on the signed-in Waiting page. "
    "Real books ask again at the next check for this connection. Books marked for tests or demos skip that check."
)
CARD_BOOKS = [
    "Once you approve, the assistant asks again at the next consent check for Claude Sonnet 5.5 from Anthropic "
    "on this connection.",
    "Withdrawing consent does not cancel a request that has already passed the check.",
    "What was already sent can't be recalled.",
]
WITHDRAWN = ("Withdrawn. The assistant asks again at the next consent check for Claude Sonnet 5.5 from Anthropic "
             "on this connection. What was already sent can't be recalled.")


@pytest.fixture
def real_books(engine, monkeypatch):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    with engine.begin() as conn:
        conn.execute(delete(db.owner).where(db.owner.c.mark.in_([DEMO_MARK, EVAL_MARK])))
    assert door.books_marked(engine) is False
    return engine


def _company(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(select(m.company.c.id)).scalar_one()


def _give_consent(engine, provider="anthropic", model="claude-sonnet-5-5") -> dict:
    route = route_for_request(provider, model, endpoint=ADDRESS)
    card = approvals.propose(engine, REGISTRY.contracts["consent_hosted_model"], dict(route))
    assert approvals.approve(engine, card.approval_id, card.digest).status == "committed"
    return route


def _live(engine, route) -> bool:
    with engine.connect() as conn:
        return consent_matches_route(live_consent(conn, _company(engine), route), route)


def _offered(engine, person) -> list[str]:
    return [entry["function"]["name"] for entry in door.tools(engine, person)]


def _withdrawn_by(engine) -> list[str]:
    with engine.connect() as conn:
        return list(conn.execute(select(m.audit_log.c.actor).where(
            m.audit_log.c.action == "hosted_consent_withdrawn").order_by(m.audit_log.c.at)).scalars())


@pytest.mark.postgres_only("more than one person in one books file")
def test_a_person_without_the_right_is_not_offered_the_withdrawal_and_is_refused(real_books):
    """Mgr may approve and post but holds no manage_secrets: the withdrawal is not offered to them and their call is
    refused with no card. On the owner's card, their Yes is refused when the card is answered and the consent stays
    live; the card still waits, and the owner's Yes withdraws."""
    route = _give_consent(real_books)
    with real_books.begin() as conn:
        add_principal(conn, "Mgr", ["view", "draft", "approve", "post"], [_company(real_books)])
    owner, mgr = door.person(real_books), door.person(real_books, "Mgr")
    assert TOOL in _offered(real_books, owner)
    assert TOOL not in _offered(real_books, mgr)

    refused = door.act(real_books, TOOL, dict(PICK), mgr)
    assert refused["kind"] == "refusal" and refused["code"] == "forbidden", refused
    assert refused["text"] == "Only a person who may approve a hosted model consent may withdraw one."
    with real_books.connect() as conn:
        assert conn.execute(select(m.approval.c.id).where(m.approval.c.contract == TOOL)).first() is None

    card = door.act(real_books, TOOL, dict(PICK), owner)
    assert card["kind"] == "card" and card["approvable"] is True, card
    answered = door.approve(real_books, card["card_id"], card["digest"], mgr)
    assert answered["kind"] == "refusal" and answered["code"] == "forbidden", answered
    assert _live(real_books, route) and _withdrawn_by(real_books) == []
    assert door.approve(real_books, card["card_id"], card["digest"], owner)["kind"] == "posted"
    assert not _live(real_books, route) and _withdrawn_by(real_books) == ["owner"]


@pytest.mark.postgres_only("more than one person in one books file")
def test_a_second_owner_may_withdraw(real_books):
    """A second person added with the owner role on an add_person card is offered the withdrawal, may approve their
    own card, and the audit row names them."""
    route = _give_consent(real_books)
    owner = door.person(real_books)
    added = door.act(real_books, "add_person", {"name": "Dana", "role": "owner"}, owner)
    assert added["kind"] == "card", added
    assert door.approve(real_books, added["card_id"], added["digest"], owner)["kind"] == "posted"
    dana = door.person(real_books, "Dana")
    assert TOOL in _offered(real_books, dana)

    card = door.act(real_books, TOOL, dict(PICK), dana)
    assert card["kind"] == "card" and card["approvable"] is True and card["prepared_by"] == "Dana", card
    assert {row["label"]: row["value"] for row in card["rows"]}["Given by"] == "owner"
    done = door.approve(real_books, card["card_id"], card["digest"], dana)
    assert done["kind"] == "posted" and done["approved_by"] == "Dana", done
    assert not _live(real_books, route)
    assert _withdrawn_by(real_books) == ["Dana"]


def test_the_card_says_how_to_withdraw_in_plain_words(real_books):
    """The consent card holds one sentence on withdrawing, beside the one that nothing sent comes back. The
    withdrawal card names the provider, the model, who gave the consent and when, and says what happens next; its
    answer says so too. A pick that is not live is refused in plain words and offers the live ones. No word names
    a tool."""
    assert TEXT["withdraw"] == WITHDRAW_SENTENCE
    route = route_for_request(*PICK.values(), endpoint=ADDRESS)
    words = card_words(route)
    assert words[words.index(TEXT["undo"]) + 1] == WITHDRAW_SENTENCE

    owner = door.person(real_books)
    empty = door.act(real_books, TOOL, dict(PICK), owner)
    assert empty["kind"] == "refusal" and empty["code"] == "consent_not_live", empty
    assert empty["text"] == "No hosted model consent is live in these books, so there is nothing to withdraw."
    assert not empty.get("choices")

    _give_consent(real_books)
    other = _give_consent(real_books, "openrouter", "qwen/qwen3.5-9b")
    with real_books.connect() as conn:
        given = conn.execute(select(m.hosted_books_consent.c.consented_at).where(
            m.hosted_books_consent.c.model_id == "claude-sonnet-5-5")).scalar_one()
    card = door.act(real_books, TOOL, dict(PICK), owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Withdraw a hosted model consent"
    assert [(row["label"], row["value"]) for row in card["rows"]] == [
        ("Company", "Stark Manufacturing"), ("Provider", "Anthropic"), ("Model", "Claude Sonnet 5.5"),
        ("Connection", f"hosted at {ADDRESS}"), ("Given by", "owner"), ("Given on", given.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))]
    assert [entry["text"] for entry in card["books"]] == CARD_BOOKS
    done = door.approve(real_books, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted" and done["text"] == WITHDRAWN, done

    again = door.act(real_books, TOOL, dict(PICK), owner)
    assert again["kind"] == "refusal" and again["code"] == "consent_not_live", again
    assert again["text"] == ("No consent for Claude Sonnet 5.5 from Anthropic is live in these books, so there is "
                             "nothing to withdraw.")
    with real_books.connect() as conn:
        remaining = live_consent(conn, _company(real_books), other)
    assert again["choices"] == [{"label": f"Qwen3.5 9B from OpenRouter (hosted at {ADDRESS})",
                                 "fields": {"provider": "openrouter", "model": "qwen/qwen3.5-9b",
                                            "consent_id": remaining["approval_id"]}}]
    assert _live(real_books, other)
    shown = [*words, card["title"], *(row["label"] for row in card["rows"]), *CARD_BOOKS, WITHDRAWN, again["text"]]
    assert not any(TOOL in text or "consent_hosted_model" in text for text in shown), shown


def test_withdrawing_one_connection_of_a_model_keeps_the_other(real_books):
    from erpclaw_core.hosted_consent import route_fields

    owner = door.person(real_books)
    grant = REGISTRY.contracts["consent_hosted_model"]
    waiting = {}
    for host in ("first.example.org", "second.example.org"):
        route = route_fields("hosted", PICK["provider"], PICK["model"], host)
        card = approvals.propose(real_books, grant, route)
        assert approvals.approve(real_books, card.approval_id, card.digest).status == "committed"
        waiting[host] = approvals.propose(real_books, grant, route)
        if host == "first.example.org":
            before_second_host = door.act(real_books, TOOL, PICK, owner)

    choose = door.act(real_books, TOOL, PICK, owner)
    assert choose["kind"] == "refusal"
    first, second = choose["choices"]
    assert "first.example.org" in first["label"] and "second.example.org" in second["label"]
    card = door.act(real_books, TOOL, first["fields"], owner)
    assert "first.example.org" in str(card["rows"])
    done = door.approve(real_books, before_second_host["card_id"], before_second_host["digest"], owner)
    assert done["kind"] == "posted", done
    assert door.approve(real_books, card["card_id"], card["digest"], owner)["kind"] == "refusal"
    with real_books.connect() as conn:
        assert dict(conn.execute(select(m.hosted_books_consent.c.endpoint_host, m.hosted_books_consent.c.status)
                                 ).all()) == {"first.example.org": "withdrawn", "second.example.org": "live"}
    assert _withdrawn_by(real_books) == ["owner"]
    a, b = waiting.values()
    assert approvals.approve(real_books, a.approval_id, a.digest).status == "superseded"
    assert approvals.approve(real_books, b.approval_id, b.digest).status == "committed"


@pytest.mark.postgres_only("more than one person in one books file")
def test_consent_approver_can_withdraw_with_only_the_consent_rights(real_books):
    _give_consent(real_books)
    with real_books.begin() as conn:
        add_principal(conn, "Reviewer", ["approve", "post", "manage_secrets"], [_company(real_books)])
    person = door.person(real_books, "Reviewer")
    offered = _offered(real_books, person)
    assert TOOL in offered and "add_customer" not in offered
    assert door.act(real_books, "add_customer", {"name": "Morgan"}, person)["code"] == "forbidden"
    card = door.act(real_books, TOOL, PICK, person)
    assert card["kind"] == "card" and card["approvable"]
    for _ in range(2):
        answered = door.approve(real_books, card["card_id"], card["digest"], person)
        assert answered["kind"] == "posted", answered
    assert _withdrawn_by(real_books) == ["Reviewer"]

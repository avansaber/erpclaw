"""Shared steps of the pay link tests: payments switched on, a Stripe key, open invoices, and Stripe's answers
scripted at the keyed transport, so every request goes through the real outside call and is kept for the test."""
from __future__ import annotations

import json
from urllib.parse import parse_qsl, urlsplit

import pytest
from sqlalchemy import select

from erpclaw_core import connector_call, connector_keys, door
from erpclaw_core.secrets import SecretValue
from erpclaw_payments import tables as t

NO_ANSWER = None  # a scripted answer that never comes: the transport fails


class StripeScript:
    """Stripe's side: each request is kept; each answer comes from the script, in order. An answer is
    (status, body) or NO_ANSWER; an empty script is no answer."""

    def __init__(self):
        self.requests: list = []
        self.answers: list = []

    def answer(self, *answers) -> None:
        self.answers.extend(answers)

    def __call__(self, request):
        self.requests.append(request)
        answer = self.answers.pop(0) if self.answers else NO_ANSWER
        if answer is NO_ANSWER:
            raise OSError("the connection closed")
        status, body = answer
        return status, body if isinstance(body, bytes) else json.dumps(body).encode()

    def calls(self) -> list[tuple[str, str]]:
        """Each request as (method, path with its query)."""
        out = []
        for request in self.requests:
            parts = urlsplit(request.url)
            out.append((request.method, parts.path + (f"?{parts.query}" if parts.query else "")))
        return out

    def form(self, index: int) -> list[tuple[str, str]]:
        return parse_qsl(self.requests[index].body.decode(), keep_blank_values=True)

    def header(self, index: int, name: str) -> str | None:
        return dict(self.requests[index].headers).get(name)


@pytest.fixture
def stripe(monkeypatch):
    """Stripe's answers scripted at the keyed transport, with a Stripe key in the store for the test."""
    script = StripeScript()
    monkeypatch.setattr(connector_call, "_send_keyed", script)
    monkeypatch.delenv("ERPCLAW_OUTSIDE_REPLAY_DIR", raising=False)
    connector_keys.install({("payments", "stripe_restricted_key"): SecretValue("rk_test_links")})
    try:
        yield script
    finally:
        connector_keys.clear()


def made_answer(link_id: str = "plink_1", url: str = "https://buy.stripe.com/test_1") -> tuple[int, dict]:
    return 200, {"id": link_id, "object": "payment_link", "active": True, "url": url}


def owner(engine):
    return door.person(engine)


def play(engine, action: str, fields: dict) -> tuple[dict, dict]:
    """One card, approved: (the card, the posted answer)."""
    person = owner(engine)
    card = door.act(engine, action, dict(fields), person)
    assert card["kind"] == "card", card
    done = door.approve(engine, card["card_id"], card["digest"], person)
    assert done["kind"] == "posted", done
    return card, done


def switch_on_payments(engine) -> None:
    card = door.act(engine, "switch_on_plugin", {"plugin": "payments"}, owner(engine))
    if card["kind"] == "card":
        done = door.approve(engine, card["card_id"], card["digest"], owner(engine))
        assert done["kind"] == "posted", done


def invoice(engine, quantity: str = "2") -> str:
    """A new open invoice of the demo books; its number."""
    _, done = play(engine, "create_invoice",
                   {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": quantity}]})
    return done["data"]["number"]


def make(engine, number: str, provider: str = "stripe") -> tuple[dict, dict]:
    """The make_pay_link card for the invoice, approved."""
    return play(engine, "make_pay_link", {"invoice": number, "provider": provider})


def links(engine) -> list[dict]:
    """Every pay link row, in the order made."""
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(
            select(t.link).order_by(t.link.c.created_at, t.link.c.id)).mappings()]


def rows(card: dict) -> dict:
    return {row["label"]: row["value"] for row in card["rows"]}

"""The invoice mail shows a confirmed pay link; without one the mail is today's.

With a confirmed link the mail card carries a "Pay link" line, the queued body
carries a "Pay online" line, and the bound PDF holds the URL. With an
unanswered link, or with payments off, the card and the mail are today's.
"""
from __future__ import annotations

import os
from email import policy
from email.parser import BytesParser
from pathlib import Path

from sqlalchemy import create_engine, select

from erpclaw_core import door, outbox
from erpclaw_core import models as m
from tests.support.demo_books import seed_demo

from pay_link_standin import install_into, plant, plant_slot
from conftest import PG_URL


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _owner(eng):
    return door.person(eng)


def _rows(card):
    return [(r["label"], r["value"]) for r in card["rows"]]


def _pay_link_rows(card):
    return [value for label, value in _rows(card) if label == "Pay link"]


def _invoice(eng):
    owner = _owner(eng)
    _, posted = _play(eng, owner, "create_invoice",
                      {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]})
    return posted["data"]["number"]


def _body(eng, number):
    with eng.connect() as conn:
        return conn.execute(select(m.outbox.c.body).where(
            m.outbox.c.subject.like(f"%{number}%")).order_by(
            m.outbox.c.created_at)).scalars().first()


def _deliver(eng, monkeypatch):
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", PG_URL)
    return outbox.deliver_pending(eng)


def _attachment_bytes(eng, number):
    with eng.connect() as conn:
        oid = conn.execute(select(m.outbox.c.id).where(
            m.outbox.c.subject.like(f"%{number}%")).order_by(
            m.outbox.c.created_at)).scalars().first()
    raw = Path(os.environ["ERPCLAW_MAIL_DIR"], f"{oid}.eml").read_bytes()
    mail = BytesParser(policy=policy.default).parsebytes(raw)
    return [(p.get_filename(), p.get_content()) for p in mail.iter_attachments()]


def _second_books(other_database):
    """Demo books on the second database, identical to the engine fixture's."""
    eng = create_engine(other_database)
    try:
        seed_demo(eng)
        return eng
    except BaseException:
        eng.dispose()
        raise


def test_mail_card_shows_a_confirmed_link_and_sends_it(engine, monkeypatch):
    install_into(monkeypatch, engine)
    plant_slot(monkeypatch)
    number = _invoice(engine)
    url = "https://buy.stripe.com/demo-mail"
    plant(number, url=url)
    owner = _owner(engine)
    card = door.act(engine, "email_invoice", {"invoice": number}, owner)
    assert card["kind"] == "card", card
    assert _pay_link_rows(card) == [f"{url} (Stripe): the mail and its PDF show it"], _rows(card)
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    body = _body(engine, number)
    assert body.endswith(f"\nPay online: {url}"), body
    assert _deliver(engine, monkeypatch)[0]["status"] == "accepted"
    found = _attachment_bytes(engine, number)
    assert [n for n, _ in found] == [f"Invoice-{number}.pdf"]
    assert url.encode() in found[0][1]


def test_mail_with_an_unanswered_link_is_todays(engine, monkeypatch):
    install_into(monkeypatch, engine)
    plant_slot(monkeypatch)
    number = _invoice(engine)
    plant(number, state="unknown", url="", link_id=None)
    owner = _owner(engine)
    card, _ = _play(engine, owner, "email_invoice", {"invoice": number})
    assert _pay_link_rows(card) == [], _rows(card)
    body = _body(engine, number)
    assert "Pay online:" not in body, body
    assert body.endswith("Thank you, Stark Manufacturing"), body


def test_mail_with_payments_off_is_todays(engine, other_database, monkeypatch):
    install_into(monkeypatch, engine)  # payments on, but no link for the invoice
    other = _second_books(other_database)
    try:
        number = _invoice(engine)
        assert _invoice(other) == number
        owner = _owner(engine)
        card, _ = _play(engine, owner, "email_invoice", {"invoice": number})
        other_card, _ = _play(other, _owner(other), "email_invoice", {"invoice": number})
        assert _pay_link_rows(card) == []
        assert _rows(card) == _rows(other_card)
        assert _body(engine, number) == _body(other, number)
    finally:
        other.dispose()

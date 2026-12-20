"""Every countdown of a waiting card reads the card's own expiry.

A card that waits for another person lives 24 hours: the waiting list, the
waiting page, the card page and the card JSON the chat counts down from all
show that time left, never 10 minutes. A card entry that names no expiry
still counts down from 10 minutes on each surface.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from erpclaw_books_server import cards as cards_mod
from erpclaw_books_server import page as page_mod
from erpclaw_books_server import waiting as waiting_mod
from erpclaw_books_server.views import card as card_view
from erpclaw_core import administration, approvals, door
from erpclaw_core import models as m
from conftest import IS_SQLITE_RUN
import pytest

PRIYA_INVOICE = {
    "customer": "Initech",
    "items": [{"item": "Motor Housing Unit", "quantity": "3", "rate": "120.00"}],
}
DAY = 24 * 60 * 60
SLACK = 120  # seconds a slow run may take between the card and the reads


def _priya_card(engine):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        if IS_SQLITE_RUN:  # file books refuse a second person at creation; seed the row as setup
            from erpclaw_core.common import new_id, now

            pid = new_id()
            conn.execute(m.principal.insert().values(
                id=pid, name="Priya", kind="person", disabled=False, grants_version=1,
                token_sha256=None, created_at=now()))
            for perm in ("view", "draft"):
                conn.execute(m.principal_grant.insert().values(
                    principal_id=pid, company_id=cid, permission=perm))
        else:
            administration.add_principal(conn, "Priya", ["view", "draft"], [cid])
    owner, priya = door.person(engine), door.person(engine, "Priya")
    card = door.act(engine, "create_invoice", dict(PRIYA_INVOICE), priya)
    assert card["kind"] == "card" and card["approvable"] is False
    return owner, card


def _page_left(html: str) -> list[int]:
    return [int(x) for x in re.findall(r'data-left="(\d+)"', html)]


def _card_page_left(html: str) -> int:
    return int(re.search(r'data-secs="(\d+)"', html).group(1))


def test_every_fallback_reads_the_real_expiry(engine):
    owner, card = _priya_card(engine)
    assert "expires_at" in card
    now = datetime.now(timezone.utc)

    store = cards_mod.CardStore()
    stored = store.add(card_result=card, preparer={"name": "Priya"}, conversation_id=None,
                       valid_for=approvals.VALID_FOR)
    assert DAY - SLACK <= (stored.expires_at - now).total_seconds() <= DAY

    shown = page_mod.card_json(stored, now)  # the card JSON the chat dock counts down from
    left = shown["expires_in_sec"]
    assert DAY - SLACK <= left <= DAY

    payload = waiting_mod.waiting_json(engine, owner, own=[],
                                       links={card["card_id"]: f"/a/{stored.page_token}"})
    [entry] = payload["others"]
    assert abs(cards_mod.seconds_left(entry, now) - left) <= SLACK

    page = waiting_mod.waiting_page(payload, "csrf", owner)
    [page_left] = _page_left(page)
    assert abs(page_left - left) <= SLACK

    assert abs(_card_page_left(card_view.card_page(shown, "csrf", owner)) - left) <= SLACK
    without_secs = {k: v for k, v in shown.items() if k != "expires_in_sec"} | {"expires_at": card["expires_at"]}
    assert abs(_card_page_left(card_view.card_page(without_secs, "csrf", owner)) - left) <= SLACK

    for seen in (left, page_left, cards_mod.seconds_left(entry, now)):
        assert seen > 600


def test_missing_expiry_keeps_the_default(engine):
    now = datetime.now(timezone.utc)
    made = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    entry = {"kind": "card", "card_id": "c-1", "digest": "d", "action": "create_invoice",
             "title": "Invoice", "prepared_by": "owner", "prepared_at": made, "rows": [],
             "state": "waits", "link": "/a/tok-default"}

    store = cards_mod.CardStore()
    stored = store.add(card_result=entry, preparer={"name": "owner"}, conversation_id=None,
                       valid_for=approvals.VALID_FOR)
    shown = page_mod.card_json(stored, now)
    assert 600 - 2 <= shown["expires_in_sec"] <= 600

    [page_left] = _page_left(waiting_mod.waiting_page({"mine": [entry], "others": [], "done": []},
                                                      "csrf", door.person(engine)))
    assert 600 - 2 <= page_left <= 600

    bare = {k: v for k, v in shown.items() if k != "expires_in_sec"}
    bare.pop("prepared_at")
    assert _card_page_left(card_view.card_page(bare, "csrf", door.person(engine))) == 600

"""The card's photo: one route serves only the photo a card shows, and every server draw shows it.

While the card waits the photo comes from the hold; after it posted, from the file kept with the expense. A card
that ended without a post, or one with no photo, answers 404; a signed-out person gets 401.
"""
from __future__ import annotations

import asyncio
import hashlib

from sqlalchemy import select

from erpclaw_books_server import cards, views
from erpclaw_books_server import waiting as waiting_mod
from erpclaw_books_server.page import card_json
from erpclaw_core import administration, door
from erpclaw_core import models as m
from erpclaw_core import uploads as core_uploads
from erpclaw_core.common import company_ctx
from file_samples import JPG_PLAIN
from test_books_server_helpers import INVOICE, asgi_full, build_open
from conftest import IS_SQLITE_RUN
import pytest

RECEIPT = {"amount_read": "23.47", "account": "Office Supplies", "receipt": "receipt.jpg"}


def _hold(engine, person="owner"):
    with engine.begin() as conn:
        return core_uploads.hold(company_ctx(conn), person, "receipt.jpg", JPG_PLAIN)


def _store(built, card) -> cards.Card:
    assert card["kind"] == "card", card
    return cards.ensure_card(built.store, card, cards.normalize_valid_for(600))


def _headers(answered) -> dict:
    return {k.decode().lower(): v.decode() for k, v in answered}


def _clerk(engine):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        if IS_SQLITE_RUN:  # file books refuse a second person at creation; seed the row as setup
            from erpclaw_core.common import new_id, now

            pid = new_id()
            conn.execute(m.principal.insert().values(
                id=pid, name="clerk", kind="person", disabled=False, grants_version=1,
                token_sha256=None, created_at=now()))
            for perm in ("view", "draft"):
                conn.execute(m.principal_grant.insert().values(
                    principal_id=pid, company_id=cid, permission=perm))
        else:
            administration.add_principal(conn, "clerk", ["view", "draft"], [cid])
    return door.person(engine, "clerk")


def test_the_photo_route_serves_only_the_cards_photo(engine):
    owner = door.person(engine)
    _hold(engine)

    async def scenario():
        built = build_open(engine, owner)
        stored = _store(built, door.act(engine, "record_expense", dict(RECEIPT), owner))
        path = f"/api/cards/{stored.page_token}/photo"
        status, answered, payload = await asgi_full(built.app, "GET", path)
        assert status == 200, payload
        assert payload == JPG_PLAIN
        headers = _headers(answered)
        assert headers["content-type"] == "image/jpeg"
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["cache-control"] == "no-store"
        assert headers["content-disposition"] == "inline"

        status, _, payload = await asgi_full(built.app, "POST", f"/api/cards/{stored.page_token}/yes",
                                             {"version": stored.version})
        assert status == 200, payload
        assert stored.state == cards.POSTED, payload
        status, _, payload = await asgi_full(built.app, "GET", path)
        assert status == 200
        assert hashlib.sha256(payload).hexdigest() == hashlib.sha256(JPG_PLAIN).hexdigest()

        plain = _store(built, door.act(engine, "create_invoice", dict(INVOICE), owner))
        status, _, _ = await asgi_full(built.app, "GET", f"/api/cards/{plain.page_token}/photo")
        assert status == 404

        _hold(engine)
        declined = _store(built, door.act(engine, "record_expense", dict(RECEIPT), owner))
        status, _, payload = await asgi_full(built.app, "POST", f"/api/cards/{declined.page_token}/no",
                                             {"version": declined.version})
        assert status == 200, payload
        assert declined.state == cards.DECLINED
        status, _, _ = await asgi_full(built.app, "GET", f"/api/cards/{declined.page_token}/photo")
        assert status == 404

        signed_in = build_open(engine, owner, open_page=False)
        waiting = _store(signed_in, door.act(engine, "record_expense", dict(RECEIPT), owner))
        for route in (f"/api/cards/{waiting.page_token}", f"/api/cards/{waiting.page_token}/photo"):
            status, _, payload = await asgi_full(signed_in.app, "GET", route)
            assert status == 401, (route, payload)

    asyncio.run(scenario())


def test_every_draw_shows_the_photo(engine):
    owner = door.person(engine)
    clerk = _clerk(engine)
    _hold(engine, "clerk")
    card = door.act(engine, "record_expense", dict(RECEIPT), clerk)
    assert card["kind"] == "card", card

    async def scenario():
        built = build_open(engine, owner)
        stored = _store(built, card)
        page = views.card_page(card_json(stored, cards.utcnow()), "", None, token=stored.page_token)
        assert f'<img class="photo" src="/api/cards/{stored.page_token}/photo"' in page
        assert "read from the photo: check it" in page
        return stored

    stored = asyncio.run(scenario())
    payload = waiting_mod.waiting_json(engine, owner, own=[], links={card["card_id"]: "/a/tok-clerk"})
    assert [c["photo"]["name"] for c in payload["others"]] == ["receipt.jpg"]
    page = waiting_mod.waiting_page(payload, "csrf", "owner")
    assert '<img class="photo" src="/api/cards/tok-clerk/photo"' in page
    assert stored.page_token not in page

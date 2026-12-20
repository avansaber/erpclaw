"""A card page is read only by a person holding the view right on its company."""
from __future__ import annotations

import pytest

import asyncio
import json

from sqlalchemy import select

from erpclaw_core import administration, door
from erpclaw_core import models as m
from erpclaw_core.approvals import VALID_FOR
from test_books_server_helpers import INVOICE, asgi_full, build_open


def _persons(engine):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, "Vera Viewer", ["view"], [cid])
        administration.add_principal(conn, "Nils Noright", [], [cid])
    return door.person(engine), door.person(engine, "Vera Viewer"), door.person(engine, "Nils Noright")


async def _sign_in(app, engine, name):
    with engine.begin() as conn:
        code = administration.mint_sign_in_code(conn, name, "owner")
    status, headers, payload = await asgi_full(app, "POST", "/api/sign-in", {"name": name, "code": code})
    assert status == 200, payload.decode()
    for key, value in headers:
        if key.lower() == b"set-cookie" and value.startswith(b"erpclaw_session="):
            return value.split(b";", 1)[0].split(b"=", 1)[1].decode()
    raise AssertionError("no session cookie")


async def _get(app, path, session):
    return await asgi_full(app, "GET", path, None,
                           headers=[(b"cookie", f"erpclaw_session={session}".encode())])


@pytest.mark.postgres_only("more than one person in one books file")
def test_card_page_and_json_need_the_view_right(engine):
    async def scenario():
        owner, viewer, noright = _persons(engine)
        built = build_open(engine, owner, open_page=False)
        result = door.act(engine, "create_invoice", dict(INVOICE), owner)
        assert result["kind"] == "card", result
        card = built.store.add(card_result=result, preparer=owner,
                               conversation_id="view-check", valid_for=VALID_FOR)
        viewer_session = await _sign_in(built.app, engine, "Vera Viewer")
        noright_session = await _sign_in(built.app, engine, "Nils Noright")

        status, _, payload = await _get(built.app, f"/a/{card.page_token}", noright_session)
        assert status == 404
        assert b"Acme Corporation" not in payload
        status, _, payload = await _get(built.app, f"/api/cards/{card.page_token}", noright_session)
        assert status == 404
        assert b"Acme Corporation" not in payload

        status, _, payload = await _get(built.app, f"/a/{card.page_token}", viewer_session)
        assert status == 200
        assert b"Acme Corporation" in payload
        status, _, payload = await _get(built.app, f"/api/cards/{card.page_token}", viewer_session)
        assert status == 200
        assert "Acme Corporation" in payload.decode()

    asyncio.run(scenario())

"""Download the feedback file from the books server.

Covers test 7. After the owner's consent card and one saved answer, `GET /feedback/file` serves the
file's exact bytes to a signed-in caller holding the download right (the owner's right to keys and consents), 401s a
signed-out caller, and answers 403 to a signed-in caller without that right, as the exports download does. Once
feedback is switched off again, the route serves no file.
"""
from __future__ import annotations

import asyncio
import json

from sqlalchemy import select

from erpclaw_core import administration, door, files, models as m
from erpclaw_core.common import company_ctx
from test_books_server_helpers import asgi_full, build_open
import pytest

PATH = "/feedback/file"


def _post(engine, action: str, fields: dict, who: dict) -> None:
    card = door.act(engine, action, fields, who)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], who)
    assert posted["kind"] == "posted", posted


async def _sign_in(app, engine, name: str) -> list:
    with engine.begin() as conn:
        code = administration.mint_sign_in_code(conn, name, "owner")
    status, headers, payload = await asgi_full(app, "POST", "/api/sign-in", {"name": name, "code": code},
                                               headers=[(b"cookie", b"")])
    assert status == 200, payload.decode()
    cookies = [value.decode().split(";", 1)[0] for key, value in headers if key.lower() == b"set-cookie"]
    assert any(c.startswith("erpclaw_session=") for c in cookies)
    return [(b"cookie", "; ".join(cookies).encode())]


def _stored_file(engine) -> bytes:
    with engine.connect() as conn:
        row = conn.execute(select(m.file_object).where(m.file_object.c.voucher_type == "feedback")
                           .order_by(m.file_object.c.created_at.desc(), m.file_object.c.id)).mappings().first()
        return files.get(company_ctx(conn), row["id"])


@pytest.mark.postgres_only("roles and grants")
def test_the_download_serves_the_file(engine):
    """Test 7: 200 with the file's bytes for the owner, 401 signed out, 403 for a manager without the right, and no
    file once feedback is switched off."""
    owner = door.person(engine)
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, "Mia", administration.ROLES["manager"], [cid])
    _post(engine, "consent_feedback", {}, owner)
    _post(engine, "give_feedback", {"answer": "The waiting list was easy to find."}, owner)
    stored = _stored_file(engine)
    built = build_open(engine, owner, open_page=False)

    async def scenario():
        owner_cookie = await _sign_in(built.app, engine, "owner")
        status, headers, payload = await asgi_full(built.app, "GET", PATH, headers=owner_cookie)
        assert status == 200, payload
        assert payload == stored
        answered = {key.decode().lower(): value.decode() for key, value in headers}
        assert answered["content-type"].startswith("application/json")
        assert answered["content-disposition"] == 'attachment; filename="erpclaw-feedback.json"'
        assert json.loads(payload)["answers"] == [{"date": "2026-10-26",
                                                   "answer": "The waiting list was easy to find."}]

        status, _, payload = await asgi_full(built.app, "GET", PATH, headers=[(b"cookie", b"")])
        assert (status, json.loads(payload)) == (401, {"error": "sign_in_needed"})

        manager_cookie = await _sign_in(built.app, engine, "Mia")
        status, _, payload = await asgi_full(built.app, "GET", PATH, headers=manager_cookie)
        assert (status, json.loads(payload)) == (403, {"error": "forbidden"})

        _post(engine, "withdraw_feedback_consent", {}, owner)
        status, _, payload = await asgi_full(built.app, "GET", PATH, headers=owner_cookie)
        assert (status, json.loads(payload)) == (404, {"error": "feedback_off"})

    asyncio.run(scenario())

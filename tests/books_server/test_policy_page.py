"""The policy page shows the owner's posting limit, the writes that always ask and the words of a policy post. It
needs `view`, offers no form to change anything, and in open mode is gated as the exports page is."""
from __future__ import annotations

import asyncio
import json

from sqlalchemy import select

from erpclaw_core import administration, door
from erpclaw_core import models as m
from test_books_server_export_download import _call, _sign_in
from test_books_server_helpers import build_open
import pytest

POSTED = "Posted within the owner's limit, without a card. Rechecked before saving."


def _limit(engine, owner, amount: str) -> None:
    card = door.act(engine, "set_policy_limit", {"amount": amount}, owner)
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"


@pytest.mark.postgres_only("roles and grants")
def test_the_policy_page_needs_view_and_shows_no_form(engine):
    """Signed out, the page sends the person to sign in and the API answers 401; a signed-in person without view
    is refused; with view, the page and the API show no limit, then the limit the owner set by its card, the
    always-ask classes and the words, with no form and no way to change the limit on the page."""
    async def scenario():
        owner = door.person(engine)
        with engine.begin() as conn:
            company = conn.execute(select(m.company.c.id)).scalar_one()
            administration.add_principal(conn, "Bo", ["view"], [company])
            administration.add_principal(conn, "Nell", [], [company])
        built = build_open(engine, owner, open_page=False)

        status, hdrs, _, _ = await _call(built.app, "GET", "/policy")
        assert (status, hdrs["location"]) == (302, "/sign-in")
        status, _, _, payload = await _call(built.app, "GET", "/api/policy")
        assert (status, json.loads(payload)) == (401, {"error": "sign_in_needed"})

        nell, _ = await _sign_in(built.app, engine, "Nell")
        for path in ("/policy", "/api/policy"):
            status, _, _, payload = await _call(built.app, "GET", path, None, nell)
            assert (status, json.loads(payload)) == (403, {"error": "forbidden"})

        bo, _ = await _sign_in(built.app, engine, "Bo")
        status, _, _, payload = await _call(built.app, "GET", "/api/policy", None, bo)
        view = json.loads(payload)
        assert status == 200 and view["limit"] is None
        assert [row["class"] for row in view["classes"]] == ["routine", "ask", "money_out", "mails", "deletion"]
        assert view["posted_words"] == POSTED

        _limit(engine, owner, "500.00")
        status, _, _, payload = await _call(built.app, "GET", "/api/policy", None, bo)
        limit = json.loads(payload)["limit"]
        assert (limit["routine_limit"], limit["currency"], limit["set_by"]) == ("500.00", "USD", "owner")
        status, hdrs, _, payload = await _call(built.app, "GET", "/policy", None, bo)
        page = payload.decode()
        assert status == 200 and "text/html" in hdrs["content-type"]
        assert "500.00 USD" in page and POSTED in page
        assert "<form" not in page and "<input" not in page and "<button" not in page
        status, _, _, _ = await _call(built.app, "POST", "/api/policy", {"amount": "10.00"}, bo)
        assert status in (404, 405)
        status, _, _, payload = await _call(built.app, "GET", "/api/policy", None, bo)
        assert json.loads(payload)["limit"]["routine_limit"] == "500.00"

    asyncio.run(scenario())


def test_open_mode_gates_the_policy_page_as_the_exports_page(engine):
    """Open mode: without the open-mode token both routes are refused with the exports page's words; with it the
    page shows the limit, with no session and no right checked."""
    async def scenario():
        from erpclaw_books_server.page import OPEN_TOKEN_NEEDED
        from test_books_server_helpers import OPEN_TOKEN

        owner = door.person(engine)
        _limit(engine, owner, "250.00")
        built = build_open(engine, owner, open_page=True)
        for path in ("/policy", "/api/policy"):
            status, _, _, payload = await _call(built.app, "GET", path)
            assert (status, json.loads(payload)) == (403, {"error": OPEN_TOKEN_NEEDED})
        status, _, _, payload = await _call(built.app, "GET", "/api/policy", None, {"erpclaw_open": OPEN_TOKEN})
        assert status == 200 and json.loads(payload)["limit"]["routine_limit"] == "250.00"

    asyncio.run(scenario())

"""A card that passes its expiry ends as "expired", not as "declined".

A card left past its expiry ends expired with approvals' own text, never
posts, and a later Yes is refused as today (too old, no further write).
A card already answered or ended stays as it is.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

from mcp import Client
from sqlalchemy import select

from erpclaw_core import approvals, door
from erpclaw_core import models as m
from erpclaw_core.approvals import GONE
from test_books_server_helpers import (Elicitation, asgi_json, build_open,
                                       changed, latest_approval, meta,
                                       newest_card, picture, pictures,
                                       tool_payload)


def _approval_row(pic_engine, card_id):
    with pic_engine.connect() as conn:
        return dict(conn.execute(select(m.approval).where(
            m.approval.c.id == card_id)).mappings().one())


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def test_expired_card_ends_expired_with_text_and_posts_nothing(engine, monkeypatch):
    # the card's own life is short: the server counts down from the card's expiry
    monkeypatch.setattr(approvals, "VALID_FOR", timedelta(seconds=1))

    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, valid_for=timedelta(seconds=1))
        elicit = Elicitation("accept")
        with pictures() as pic:
            before = picture(pic)
            async with Client(built.mcp_server, mode="legacy",
                              elicitation_callback=elicit) as client:
                result = await client.call_tool(
                    "add_customer", {"name": "Old Customer"}, meta=meta("s-old"))
                out = tool_payload(result)
                assert out == {"kind": "too_old", "action": "add_customer",
                               "text": "The card was not answered in time. Nothing was saved."}
                card = newest_card(built, "s-old")
                assert card is not None and card.state == "too_old"
                card_id, _ = latest_approval(pic)
                assert card_id == card.card_id
                row = _approval_row(pic, card_id)
                assert row["status"] == "expired"
                decided = json.loads(row["decision_json"])
                assert decided["status"] == "expired"
                assert decided["text"] == GONE["expired"]
                assert row["decided_at"] is not None
                gap = abs((_aware(row["decided_at"]) - card.expires_at).total_seconds())
                assert gap < 10, gap
                settled = picture(pic)
                token = card.page_token
                version = card.version
                status, answered = await asgi_json(built.app, "POST", f"/api/cards/{token}/yes",
                                                   {"version": version})
                assert status == 200 and answered["state"] == "too_old"
                assert picture(pic) == settled
                row_after = _approval_row(pic, card_id)
                assert row_after["status"] == "expired"
                result = await client.call_tool("get_approval_status", {}, meta=meta("s-old"))
                assert tool_payload(result)["outcome"]["kind"] == "too_old"
            after = picture(pic)
        assert set(changed(before, after)) == {"approval"}

    asyncio.run(scenario())


def test_expire_leaves_ended_card_as_it_is(engine):
    owner = door.person(engine)
    made = door.act(engine, "add_customer", {"name": "Kept Co"}, owner)
    assert made["kind"] == "card"
    declined = door.decline(engine, made["card_id"], owner)
    assert declined["kind"] == "declined"
    with engine.connect() as conn:
        before = dict(conn.execute(select(m.approval).where(
            m.approval.c.id == made["card_id"])).mappings().one())
    assert before["status"] == "declined"
    result = door.expire(engine, made["card_id"], owner)
    assert result["kind"] == "refusal" and result["code"] == "declined"
    with engine.connect() as conn:
        after = dict(conn.execute(select(m.approval).where(
            m.approval.c.id == made["card_id"])).mappings().one())
    assert after["status"] == "declined"
    assert after["decision_json"] == before["decision_json"]


def test_door_expire_forces_expired_and_later_approve_is_refused(engine):
    owner = door.person(engine)
    made = door.act(engine, "add_customer", {"name": "Soon Old Co"}, owner)
    assert made["kind"] == "card"
    result = door.expire(engine, made["card_id"], owner)
    assert result["kind"] == "expired"
    assert result["text"] == GONE["expired"]
    with engine.connect() as conn:
        row = dict(conn.execute(select(m.approval).where(
            m.approval.c.id == made["card_id"])).mappings().one())
    assert row["status"] == "expired"
    assert json.loads(row["decision_json"])["text"] == GONE["expired"]
    refused = door.approve(engine, made["card_id"], made["digest"], owner)
    assert refused["kind"] == "refusal" and refused["code"] == "expired"

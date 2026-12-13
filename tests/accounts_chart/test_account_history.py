"""list_account_history reads an account's recorded changes, newest first, page by page."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id


def _done(engine, action, fields) -> dict:
    owner = door.person(engine)
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    done = door.approve(engine, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    return done


def _read(engine, fields) -> dict:
    out = door.act(engine, "list_account_history", fields, door.person(engine))
    assert out["kind"] == "read", out
    return out


def test_history_lists_changes_newest_first(engine):
    _done(engine, "add_account", {"name": "Travel", "parent": "6000", "number": "6020"})
    _done(engine, "change_account", {"account": "6020", "name": "Trips"})
    _done(engine, "change_account", {"account": "6020", "archived": True})
    out = _read(engine, {"account": "6020"})
    data = out["data"]
    assert (data["account"], data["page"], data["count"]) == ("6020", 1, 3)
    assert [row["action"] for row in data["rows"]] == ["change_account", "change_account", "add_account"]
    assert data["rows"][0]["detail"] == {"frozen": {"old": False, "new": True}}
    assert data["rows"][1]["detail"] == {"name": {"old": "Travel", "new": "Trips"}}
    assert all(set(row) == {"at", "actor", "action", "detail"} for row in data["rows"])
    assert [row["at"] for row in data["rows"]] == sorted((row["at"] for row in data["rows"]), reverse=True)
    assert all(row["actor"] for row in data["rows"])
    assert out["text"].split("\n")[0] == "Changes to 6020 Trips, page 1."

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        aid = conn.execute(select(m.account.c.id).where(m.account.c.company_id == ctx.company_id,
                                                        m.account.c.number == "6020")).scalar_one()
        start = datetime(2020, 1, 1, tzinfo=timezone.utc)
        conn.execute(m.audit_log.insert(), [
            {"id": new_id(), "company_id": ctx.company_id, "at": start + timedelta(minutes=i), "actor": "seed",
             "action": "change_account", "document_type": "account", "document_id": aid, "detail": None}
            for i in range(23)])
    first = _read(engine, {"account": "6020"})["data"]
    second = _read(engine, {"account": "6020", "page": 2})["data"]
    assert (first["count"], len(first["rows"]), len(second["rows"])) == (26, 25, 1)
    assert second["rows"][0]["at"] == start.isoformat()

    out = door.act(engine, "list_account_history", {"account": "Nowhere at all"}, door.person(engine))
    assert out["kind"] == "refusal", out
    assert out["code"] == "account_unknown"

"""A database error in the repeat lookup never ends an approval."""
from __future__ import annotations

import json
import logging
from unittest import mock

from sqlalchemy import select, text
from sqlalchemy.engine.base import Connection as SAConnection

from erpclaw_core import door

BOOM_TABLE = "missing_table_boom"


def _owner(engine):
    return door.person(engine)


def _post(engine, owner, action: str, fields: dict, conversation_id=None):
    card = door.act(engine, action, dict(fields), owner, conversation_id)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _repeat_notes(card: dict) -> list[str]:
    return [w for w in card.get("warnings", []) if "was posted" in w]


def _invoice_fields() -> dict:
    return {"customer": "Acme Corporation",
            "items": [{"item": "Copper Wire", "quantity": "2"}]}


def _fail_lookup_inner():
    """Fail the repeat lookup with a real database error, inside the lookup.

    A SELECT called from ``_find_repeat_inner`` runs a query against a
    missing table instead. That statement fails in PostgreSQL and aborts the
    current transaction -- or only the savepoint, when the lookup runs in
    one -- so the test proves the savepoint contains it. Savepoint control
    statements pass through untouched.
    """
    from sqlalchemy.sql.selectable import Select

    orig = SAConnection.execute

    def _execute(self, statement, *args, **kwargs):
        import traceback

        if isinstance(statement, Select):
            for frame in traceback.extract_stack():
                if frame.name == "_find_repeat_inner":
                    return orig(self, text(f"SELECT * FROM {BOOM_TABLE}"))
        return orig(self, statement, *args, **kwargs)

    return mock.patch.object(SAConnection, "execute", _execute)


def test_db_error_at_approval_still_posts_carries_note_and_logs(engine, caplog):
    from erpclaw_core import models as m

    owner = _owner(engine)
    _post(engine, owner, "create_invoice", _invoice_fields())
    second = door.act(engine, "create_invoice", _invoice_fields(), owner)
    assert second["kind"] == "card", second
    shown = _repeat_notes(second)
    assert len(shown) == 1, second["warnings"]

    with caplog.at_level(logging.WARNING, logger="erpclaw_core.repeat_note"):
        with _fail_lookup_inner():
            approved = door.approve(engine, second["card_id"], second["digest"], owner)
    assert approved["kind"] == "posted", approved
    matching = [r for r in caplog.records if BOOM_TABLE in r.getMessage()]
    assert len(matching) == 1, caplog.text
    assert "Acme" not in matching[0].getMessage()
    assert "Copper" not in matching[0].getMessage()
    with engine.connect() as conn:
        stored = json.loads(conn.execute(select(m.approval.c.card_json).where(
            m.approval.c.id == second["card_id"])).scalar_one())
    assert shown[0] in stored["warnings"]


def test_db_error_at_propose_still_makes_card(engine):
    owner = _owner(engine)
    _post(engine, owner, "create_invoice", _invoice_fields())
    with _fail_lookup_inner():
        second = door.act(engine, "create_invoice", _invoice_fields(), owner)
    assert second["kind"] == "card", second

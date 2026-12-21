"""Some harmless lines are withheld whole from older stored text, because they are written the way a secret can be.

One has more joined to a quoted value. The other names a sign-in header and goes on to a later line.
"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from erpclaw_core import credentials, door, models as m

# Each case: an ordinary line with no secret in it, and words of it that must not be shown.
HARMLESS = {
    "joined": ('password: "quiet" & more words', ["quiet", "more words"]),
    "later_line": ("Authorization: needed\nbefore Friday", ["needed", "before Friday"]),
}


@pytest.mark.parametrize("case", HARMLESS)
def test_a_harmless_line_written_as_a_secret_can_be_is_withheld_whole(engine, case):
    written, unseen = HARMLESS[case]
    assert credentials.shown_text(written, "field 1") == "Withheld (field 1)."
    owner = door.person(engine)
    card = door.act(engine, "add_customer", {"name": "Alder Trading"}, owner)
    assert card["kind"] == "card", card
    assert door.decline(engine, card["card_id"], owner, "not now")["kind"] == "declined"
    where = m.approval.c.id == card["card_id"]
    with engine.begin() as conn:
        assert conn.scalar(select(m.approval.c.decision_json).where(where))
        conn.execute(m.approval.update().where(where)
                     .values(decision_json=json.dumps({"status": "declined", "text": written})))
    replay = door.approve(engine, card["card_id"], card["digest"], owner)
    assert replay["text"].startswith("Withheld (field "), replay
    assert not any(words in json.dumps(replay) for words in unseen), replay

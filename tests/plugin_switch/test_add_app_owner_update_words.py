"""The card that adds an app, and its answer, say that the owner update adds the app, not a start.

Only the owner update (`erpclaw-books-update`) records a newly approved app, switched off; a plain start of the
books server records none. So the card's "Your books" line, the answer after the Yes and the tool's own words
name that command, and none of them says that a start alone adds the app.
"""
from __future__ import annotations

import pytest

from erpclaw_core import door
from erpclaw_core.plugins import REGISTRY
from test_add_app_card import _install_status, _owner, _roots, _stage
from wheels import NAME

pytestmark = pytest.mark.postgres_only(reason="outside apps")

CARD_LINE = ("Nothing changes now. When the owner runs erpclaw-books-update, the app is added switched off; its own "
             "switch-on card turns it on.")
POSTED_TAIL = "is recorded for these books. When the owner runs erpclaw-books-update, the app is added switched off."
TOOL_WORDS = "A new app is added switched off when the owner runs erpclaw-books-update;"
OLD = "When ERPClaw starts again, the app is added"


def test_the_card_and_its_answer_name_the_owner_update(engine, tmp_path, monkeypatch):
    roots = _roots(tmp_path, monkeypatch)
    staged = _stage(tmp_path, monkeypatch, roots)
    owner = _owner(engine)
    card = door.act(engine, "add_app", {"candidate_id": staged["candidate_id"]}, owner)
    assert card["kind"] == "card", card
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Your books"] == CARD_LINE

    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"].endswith(POSTED_TAIL), posted["text"]
    assert OLD not in posted["text"]
    # the Yes records the approval only: the app is not added until the owner update runs
    assert _install_status(engine, NAME) is None and NAME not in REGISTRY.plugins


def test_the_tool_words_name_the_owner_update():
    words = REGISTRY.contracts["add_app"].description
    assert TOOL_WORDS in words, words
    assert "when ERPClaw starts again" not in words

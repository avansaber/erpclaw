"""The server says which books it serves, in one short text."""
from __future__ import annotations

from conftest import drop_everything, empty_books
from erpclaw_books_server.text import ONE_PERSON, ROLE_GENERAL, build
from erpclaw_core import db, dialect, setup

SET_UP_TEXT = ("Books of Stark Manufacturing. Currency: USD. Books date: 2026-11-15. "
               "A read tool answers at once. A change tool prepares a card, "
               "and a signed-in person answers it on the card page.")
NOT_SET_UP_TEXT = "The company is not set up yet. The only tool is set_up_company."


def test_build_returns_set_up_text_byte_for_byte(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    one_person = " " + ONE_PERSON if dialect.is_sqlite(engine) else ""
    assert build(engine) == SET_UP_TEXT + " " + ROLE_GENERAL + one_person


def test_build_returns_not_set_up_text_before_setup():
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng)
        assert build(eng) == NOT_SET_UP_TEXT
    finally:
        drop_everything(eng)
        eng.dispose()


def test_build_text_holds_no_card_id_digest_or_link(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    texts = [build(engine)]
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng)
        texts.append(build(eng))
    finally:
        drop_everything(eng)
        eng.dispose()
    for text in texts:
        assert "card_id" not in text
        assert "digest" not in text
        assert "http" not in text

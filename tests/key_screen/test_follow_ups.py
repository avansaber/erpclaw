"""A secret that starts on a later line, a repeated JSON name, a bad log line, and a token shaped like a key."""
from __future__ import annotations

import base64
import json
import logging
import secrets
from datetime import timedelta

import pytest
from sqlalchemy import select

from erpclaw_books_server import cards, settings, signin
from erpclaw_core import administration, credentials, door, models as m
from erpclaw_core.plugins import REGISTRY

SHAPE = "".join(("sk-", "example" * 4))
#: 43 characters, as a random token has, and shaped like a key.
TOKEN_SHAPE = "".join(("sk-", "a" * 40))


def _warn_on_preview(monkeypatch, name, warning):
    contract = REGISTRY.contracts[name]
    preview = contract.preview

    def made_with_warning(ctx, inp):
        made = preview(ctx, inp)
        warning(made)
        return made

    monkeypatch.setattr(contract, "preview", made_with_warning)


# Each case: a note whose secret starts below the line that names it, and the words that must be gone.
BELOW = {
    "scheme": ("use Authorization: Basic\ndXNlcjpwYXNzd29yZDEyMw== for the feed", ["dXNlcjpw"]),
    "block": ("password: |\n  quiet meadow", ["quiet meadow"]),
    "folded": ("password: >-\n  quiet meadow", ["quiet meadow"]),
    "bracket": ('{"secret": [\n "tin owl",\n "red fox"]}', ["tin owl", "red fox"]),
    "open_list": ('secret: ["tin owl",\n "red fox"]', ["tin owl", "red fox"]),
}


@pytest.mark.parametrize("case", BELOW)
def test_a_secret_that_starts_below_its_line_is_withheld(engine, case):
    written, gone = BELOW[case]
    owner = door.person(engine)
    card = door.act(engine, "add_customer", {"name": "Alder Trading"}, owner)
    assert card["kind"] == "card", card
    assert door.decline(engine, card["card_id"], owner, written)["kind"] == "declined"
    where = m.approval.c.id == card["card_id"]
    with engine.begin() as conn:
        stored = conn.scalar(select(m.approval.c.decision_json).where(where))
        assert json.loads(stored)["note"].startswith("Withheld (field ")
        assert not any(word in stored for word in gone)
        conn.execute(m.approval.update().where(where)
                     .values(decision_json=json.dumps({"status": "declined", "text": written})))
    replay = door.approve(engine, card["card_id"], card["digest"], owner)
    assert replay["text"].startswith("Withheld (field "), replay
    assert not any(word in json.dumps(replay) for word in gone)


@pytest.mark.parametrize("held", [
    f'{{"a":"{SHAPE}","a":"x"}}',
    '{"a":"s\\u006b-' + "example" * 4 + '","a":"x"}',  # the dropped value, its key written escaped
    '{"api_key":"v","api_key":""}',
    f'use {{"a":"{SHAPE}","a":"x"}}',
])
def test_every_pair_of_a_repeated_name_is_read(engine, monkeypatch, held):
    assert credentials.check(held)
    assert credentials.screen({"memo": held}) == {"memo": "Withheld (field 1)."}
    _warn_on_preview(monkeypatch, "add_customer", lambda made: made.card.warnings.append(held))
    refused = door.act(engine, "add_customer", {"name": "Birch Trading"}, door.person(engine))
    assert refused["kind"] == "refusal" and refused["code"] == "credential_refused", refused
    assert held not in json.dumps(refused)
    with engine.connect() as conn:
        assert conn.execute(select(m.approval.c.id)).all() == []


def test_a_card_is_judged_the_same_when_proposed_and_when_approved(engine, monkeypatch):
    """A card value that is itself compact JSON is read by its decoded values both times."""
    held = json.dumps({"method": "Bearer cheque", "to": "Acme"}, separators=(",", ":"))
    assert credentials.check(held) and not credentials.holds_key({"warnings": [held]})
    _warn_on_preview(monkeypatch, "add_customer", lambda made: made.card.warnings.append(held))
    owner = door.person(engine)
    card = door.act(engine, "add_customer", {"name": "Cedar Trading"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted


class _NoText:
    def __str__(self):
        raise RuntimeError("no text")


def test_a_bad_log_line_does_not_stop_a_door_call(engine, monkeypatch, caplog):
    log = logging.getLogger("a_library_outside_core")

    def bad_lines(made):
        log.warning("%d rows", "x")
        log.warning("%d rows", SHAPE)
        log.warning("%(missing)s", {"held": SHAPE})
        log.warning("counted", extra={"thing": _NoText()})

    _warn_on_preview(monkeypatch, "add_customer", bad_lines)
    owner = door.person(engine)
    with caplog.at_level(logging.WARNING, logger=log.name):
        card = door.act(engine, "add_customer", {"name": "Hazel Trading"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    lines = [r for r in caplog.records if r.name == log.name]
    assert lines and {r.getMessage() for r in lines} == {credentials.UNFORMATTED_LOG, "counted"}
    assert all("Withheld" in r.thing for r in lines if r.getMessage() == "counted")
    assert SHAPE not in caplog.text


def _first_key_shaped(monkeypatch, module, name, first):
    """The next random value is `first`; the ones after it are real."""
    real, waiting = getattr(module, name), [first]
    monkeypatch.setattr(module, name, lambda *args: waiting.pop() if waiting else real(*args))
    return waiting


def test_a_random_token_shaped_like_a_key_is_made_again(engine, monkeypatch):
    assert len(TOKEN_SHAPE) == 43 and credentials.check(TOKEN_SHAPE)
    owner = door.person(engine)
    card = door.act(engine, "add_customer", {"name": "Maple Trading"}, owner)
    with engine.begin() as conn:
        code = administration.mint_sign_in_code(conn, owner["name"], owner["name"])
    makers = {
        "page": lambda: cards.CardStore().add(card_result=card, preparer=owner, conversation_id=None,
                                              valid_for=timedelta(minutes=10)).page_token,
        "session": lambda: signin.sign_in(engine, owner["name"], code, None),
        "csrf": signin.new_csrf,
        "open": settings.mint_open_token,
    }
    for name, make in makers.items():
        waiting = _first_key_shaped(monkeypatch, secrets, "token_urlsafe", TOKEN_SHAPE)
        token = make()
        assert not waiting and token != TOKEN_SHAPE and len(token) == 43 and not credentials.check(token), name
        monkeypatch.undo()


def test_api_token_and_sign_in_code_shaped_like_a_key_are_made_again(engine, monkeypatch):
    owner = door.person(engine)
    waiting = _first_key_shaped(monkeypatch, secrets, "token_urlsafe", TOKEN_SHAPE)
    with engine.begin() as conn:
        token = administration.issue_token(conn, owner["name"])
    assert not waiting and token != TOKEN_SHAPE and not credentials.check(token)
    shaped = base64.b32decode("AKIA" + "A" * 22 + "======")  # its code begins as a cloud access key does
    assert credentials.check(base64.b32encode(shaped).decode().rstrip("="))
    waiting = _first_key_shaped(monkeypatch, secrets, "token_bytes", shaped)
    with engine.begin() as conn:
        code = administration.mint_sign_in_code(conn, owner["name"], owner["name"])
    assert not waiting and not credentials.check(code)

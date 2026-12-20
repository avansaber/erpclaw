"""JSON that a string holds: an object under a credential's name is withheld as a plain value is."""
from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import func, select

from erpclaw_books_server import page
from erpclaw_core import credentials, door, models as m
from erpclaw_core.plugins import REGISTRY

SHAPE = "".join(("sk-", "example" * 4))
# Each case: a string that is a JSON document, and the words that must be gone.
HELD = {
    "object": ('{"password": {"value": "hunter2"}}', "hunter2"),
    "scheme": ('{"Authorization": {"Basic": "dXNlcjpwYXNzd29yZDEyMw=="}}', "dXNlcjpw"),
    "in_a_list": ('[{"api_key": {"live": "0f9c2d7be1aa"}}]', "0f9c2d7be1aa"),
    "below": ('{"feed": [{"password": [{"value": ["hunter2"]}]}]}', "hunter2"),
    "longer_name": ('{"smtp_password": {"value": "hunter2"}}', "hunter2"),
    "longer_name_plain": ('{"smtp_password": "hunter2"}', "hunter2"),
    "held_twice": (json.dumps({"note": '{"password": {"value": "hunter2"}}'}), "hunter2"),
}


def _warn_on_preview(monkeypatch, warning):
    contract = REGISTRY.contracts["add_customer"]
    preview = contract.preview

    def made_with_warning(ctx, inp):
        made = preview(ctx, inp)
        made.card.warnings.append(warning)
        return made

    monkeypatch.setattr(contract, "preview", made_with_warning)


def _customers(engine, name):
    with engine.connect() as conn:
        return conn.scalar(select(func.count()).select_from(m.party).where(m.party.c.name == name))


@pytest.mark.parametrize("case", HELD)
def test_an_object_under_a_key_name_is_refused_when_proposed(engine, monkeypatch, case):
    held, gone = HELD[case]
    _warn_on_preview(monkeypatch, held)
    refused = door.act(engine, "add_customer", {"name": "Larch Trading"}, door.person(engine))
    assert refused["kind"] == "refusal" and refused["code"] == "credential_refused", refused
    assert gone not in json.dumps(refused)
    with engine.connect() as conn:
        assert conn.execute(select(m.approval.c.id)).all() == []


@pytest.mark.parametrize("case", HELD)
def test_an_object_under_a_key_name_is_refused_when_approved(engine, monkeypatch, case):
    """A card stored before this check, with its own digest, is refused and posts nothing."""
    held, gone = HELD[case]
    _warn_on_preview(monkeypatch, held)
    owner = door.person(engine)
    with monkeypatch.context() as earlier:
        earlier.setattr(credentials, "_holds_key", lambda text: False)
        card = door.act(engine, "add_customer", {"name": "Rowan Trading"}, owner)
    assert card["kind"] == "card", card
    with engine.connect() as conn:
        stored = conn.scalar(select(m.approval.c.card_json).where(m.approval.c.id == card["card_id"]))
    assert gone in stored
    refused = door.approve(engine, card["card_id"], card["digest"], owner)
    assert refused["kind"] == "refusal" and refused["code"] == "credential_refused", refused
    assert gone not in json.dumps(refused)
    assert _customers(engine, "Rowan Trading") == 0


@pytest.mark.parametrize("case", HELD)
def test_an_object_under_a_key_name_is_withheld_in_a_page_reply(case):
    held, gone = HELD[case]
    body = page.JSONResponse({"number": "PAY-1", "memo": held}).body
    assert json.loads(body) == {"number": "PAY-1", "memo": "Withheld (field 2)."}
    assert gone not in body.decode()


def test_ordinary_held_json_and_a_real_schema_stay():
    schema = {"properties": {"token": {"type": "string"}}}
    assert credentials.check(schema) is None and credentials.screen(schema) is schema
    for held in ('{"method":"Bearer cheque","to":"Acme"}', '{"password": {}}', '{"token": [null, ""]}',
                 '{"tokens": {"bus": 4}}'):
        assert credentials.screen({"memo": held}) == {"memo": held}
        assert not credentials.holds_key({"memo": held})


def test_a_copied_audit_row_in_a_string_hides_no_key():
    company = str(uuid.uuid4())
    row = {"document_type": "secret", "action": "set_secret", "detail": {"secret": "smtp_password", "for": company}}
    assert credentials.screen(row) == row  # the credential store's own audit row names a slot, not a value
    copied = ('{"document_type":"secret","action":"set_secret","detail":'
              f'{{"secret":"{SHAPE}","secret":"smtp_password","for":"{company}"}}}}')
    assert credentials.holds_key({"memo": copied})
    assert credentials.screen({"memo": copied}) == {"memo": "Withheld (field 1)."}

"""A match is decided value by value, and a removed secret is removed whole."""
from __future__ import annotations

import asyncio
import json
import logging
import os

import pytest
from mcp import Client
from mcp.types import CallToolResult, TextContent
from sqlalchemy import func, select

from erpclaw_books_server import page, tools
from erpclaw_books_server.app import build_app
from erpclaw_core import credentials, db, door, models as m
from erpclaw_core.common import Refusal, audit, company_ctx
from erpclaw_core.plugins import REGISTRY
from support.ports import free_port
from tests.books_server.test_books_server_helpers import asgi_full, build_open, meta, tool_payload
from tests.test_upload_route import _call, _settings, _sign_in

SHAPE = "".join(("sk-", "example" * 4))
WORDING = "Bearer cheque"


async def _raw_call(client, action, arguments, session_id, call_id):
    params = {"name": action, "arguments": arguments, "_meta": meta(session_id)}
    raw = await client.session._dispatcher.send_raw_request("tools/call", params, {"request_id": call_id})
    return tool_payload(CallToolResult.model_validate(raw))


def test_ordinary_payment_words_are_proposed_shown_posted_and_replayed(engine):
    owner = door.person(engine)
    args = {"customer": "Acme Corporation", "amount": "250.00", "reference": WORDING}

    async def play():
        built = build_app(engine, settings=_settings(link_request="off"), person_resolver=lambda ctx: owner)
        cookies = await _sign_in(built.app, engine, owner["name"])
        async with Client(built.mcp_server, mode="legacy") as client:
            offered = await _raw_call(client, "record_payment", args, "s-words", "pay")
            assert offered["kind"] == "card_waits", offered
            status, listing, _ = await _call(built.app, "GET", "/api/waiting", cookies=cookies)
            assert status == 200
            [shown] = json.loads(listing)["mine"]
            assert WORDING in json.dumps(shown) and "250.00" in json.dumps(shown)
            token = shown["link"].rsplit("/", 1)[-1]
            for path in ("/waiting", shown["link"]):
                status, html, _ = await _call(built.app, "GET", path, cookies=cookies)
                assert status == 200 and WORDING.encode() in html and b"Withheld" not in html
                assert b"250.00" in html
            status, one, _ = await _call(built.app, "GET", f"/api/cards/{token}", cookies=cookies)
            assert status == 200 and json.loads(one)["state"] == "waits" and WORDING in one.decode()
            body = json.dumps({"csrf": cookies["erpclaw_csrf"], "version": shown["version"]}).encode()
            status, answer, _ = await _call(built.app, "POST", f"/api/cards/{token}/yes", body, cookies=cookies)
            posted = json.loads(answer)
            assert status == 200 and posted["state"] == "posted", posted
            assert "Withheld" not in answer.decode() and WORDING in answer.decode()
            status, again, _ = await _call(built.app, "POST", f"/api/cards/{token}/yes", body, cookies=cookies)
            assert status == 200 and json.loads(again)["state"] == "posted" and "Withheld" not in again.decode()
            replay = await _raw_call(client, "record_payment", args, "s-words", "pay")
            assert replay["kind"] == "posted", replay
        return built.store.by_token(token, page.utcnow()), replay

    card, replay = asyncio.run(play())
    repeated = door.approve(engine, card.card_id, card.digest, owner)
    assert repeated["kind"] == "posted" and repeated["data"] == replay["data"]
    assert repeated["data"]["number"] and "250.00" in json.dumps(repeated)
    assert "Withheld" not in json.dumps([repeated, replay])
    with engine.connect() as conn:
        stored = conn.execute(select(m.operation_outcome.c.result_json).where(
            m.operation_outcome.c.approval_id == card.card_id)).scalar_one()
        card_json = conn.scalar(select(m.approval.c.card_json).where(m.approval.c.id == card.card_id))
    assert WORDING in card_json and "Withheld" not in stored


def test_a_method_in_ordinary_words_posts(engine):
    owner = door.person(engine)
    card = door.act(engine, "record_payment", {"customer": "Acme Corporation", "amount": "12.00",
                                               "method": WORDING.lower(), "reference": WORDING}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted" and "Withheld" not in json.dumps(posted), posted


def test_values_are_read_one_at_a_time():
    record = {"method": WORDING, "rows": [["Bearer cheque", "Applied"], ["https://acme.example",
                                                                         {"email": "bob@acme.example"}]],
              "label": "Authorization:", "number": "PAY-1"}
    assert credentials.screen(record) is record
    reply = page.JSONResponse(record)
    assert json.loads(reply.body) == record
    markup = (f"<table><tr><td>{WORDING}</td></tr><tr><td>Authorization:</td></tr></table>"
              f"<input value=\"{WORDING}\"><style>td {{ color: red }}</style>")
    assert door.serialize_reply(markup, html=True) == markup
    for held_key in (f"<td>{SHAPE}</td>", f"<input value=\"{SHAPE}\">", f"<!-- {SHAPE} -->",
                     f"<script>var held = \"{SHAPE}\";</script>"):
        assert door.serialize_reply(held_key, html=True) == "Withheld (field 1)."
    plain = CallToolResult(content=[TextContent(type="text", text=json.dumps({"label": "Authorization:", "n": 1}))])
    assert credentials.check(tools._reply_values(plain)) is None


def test_a_named_field_is_withheld_and_the_reply_stays_an_object():
    opaque = "-".join(("opaque", "listed", "value"))
    record = {"number": "PAY-1", "api_key": [opaque]}
    assert credentials.check(record) == "password_assignment"
    shown = credentials.screen(record)
    assert shown == {"number": "PAY-1", "field 2": "Withheld (field 2)."}
    assert credentials.check(shown) is None
    for root in (record, {"api_key": opaque}, {SHAPE: "x"}):
        body = json.loads(page.JSONResponse(root).body)
        assert isinstance(body, dict) and opaque not in json.dumps(body) and SHAPE not in json.dumps(body)
    assert isinstance(json.loads(page.JSONResponse([record]).body), list)


def test_a_refusal_keeps_its_sentence_and_names_the_position(engine, monkeypatch):
    owner = door.person(engine)
    contract = REGISTRY.contracts["add_customer"]
    preview = contract.preview

    def unsafe_preview(ctx, inp):
        made = preview(ctx, inp)
        made.card.warnings.append(f"Held {SHAPE}")
        return made

    monkeypatch.setattr(contract, "preview", unsafe_preview)
    refused = door.act(engine, "add_customer", {"name": "Linden Trading"}, owner)
    assert refused["kind"] == "refusal" and refused["code"] == "credential_refused"
    assert refused["text"].startswith(f"{credentials.CREDENTIAL_REFUSED} Withheld (")
    assert SHAPE not in json.dumps(refused)
    with engine.begin() as conn:
        with pytest.raises(Refusal) as row:
            audit(company_ctx(conn), "legacy_import", detail={"row": [SHAPE]})
        assert row.value.message == f"{credentials.CREDENTIAL_REFUSED} Withheld (row 1)."
        audit(company_ctx(conn), "legacy_import", detail={"method": WORDING, "label": "Authorization:"})
        assert conn.scalar(select(func.count()).select_from(m.audit_log).where(
            m.audit_log.c.action == "legacy_import")) == 1


# Each case: the note as written, what stays of it, and the words that must be gone.
CASES = {
    "basic": ("use Authorization: Basic dXNlcjpwYXNzd29yZDEyMw== for the feed", "use  for the feed",
              ["dXNlcjpw"]),
    "token": ("send Authorization: Token 9944b09199c62bcf9418ad846dd0e4bb today", "send  today", ["9944b0"]),
    "words": ("kept password: correct horse battery\nsecond line", "kept \nsecond line",
              ["correct", "horse", "battery"]),
    "escaped": (r'say \"password\": \"my long pass phrase\" end', "say  end", ["long pass", "phrase"]),
    "encoded_name": (r'{"pass\u0077ord": "hunter2"}', None, ["hunter2"]),
    "past_budget": ("[x " * 70 + r'{"pass\u0077ord": "hunter2"}', None, ["hunter2"]),
}


@pytest.mark.parametrize("case", CASES)
def test_a_removed_secret_is_removed_whole_when_stored_and_on_replay(engine, case):
    written, kept, gone = CASES[case]
    owner = door.person(engine)
    card = door.act(engine, "add_customer", {"name": "Willow Trading"}, owner)
    assert card["kind"] == "card"
    assert door.decline(engine, card["card_id"], owner, written)["kind"] == "declined"
    where = m.approval.c.id == card["card_id"]
    with engine.begin() as conn:
        stored = conn.scalar(select(m.approval.c.decision_json).where(where))
        note = json.loads(stored)["note"]
        assert note == kept if kept is not None else note.startswith("Withheld (field ")
        assert not any(word in stored for word in gone)
        # A decision kept before this check: its text is screened when it is replayed.
        conn.execute(m.approval.update().where(where)
                     .values(decision_json=json.dumps({"status": "declined", "text": written})))
    replay = door.approve(engine, card["card_id"], card["digest"], owner)
    assert replay["code"] == "declined"
    assert replay["text"] == kept if kept is not None else replay["text"].startswith("Withheld (field ")
    assert not any(word in json.dumps(replay) for word in gone)


def test_a_held_back_card_is_logged_by_position(engine, caplog):
    owner = door.person(engine)
    card = door.act(engine, "add_customer", {"name": "Elm Trading"}, owner)
    assert card["kind"] == "card"
    with engine.begin() as conn:
        conn.execute(m.principal.update().where(m.principal.c.id == owner["id"]).values(name=SHAPE))
    with caplog.at_level(logging.WARNING, logger=door.__name__):
        assert door.own_waiting(engine, owner) == []
    [record] = [r for r in caplog.records if r.name == door.__name__]
    assert record.getMessage() == "waiting card 1 is held back from the list (credential_refused)"
    assert SHAPE not in caplog.text


def test_an_export_link_stays_with_its_file(engine, caplog):
    owner = door.person(engine)
    exported = door.act(engine, "export_books", {}, owner)
    directory = db.data_root() / "exports"
    stored = (directory / exported["data"]["path"]).rename(directory / (SHAPE + ".zip"))
    wanted = stored.read_bytes()
    os.utime(stored, (1700000000, 1700000000))
    token = format(8, "043d")
    built = build_open(engine, owner, open_token=token, port=free_port())
    later = directory / "later.zip"

    async def play():
        _, headers, _ = await asgi_full(built.app, "GET", "/exports", query=f"token={token}".encode())
        cookie = [(b"cookie", dict(headers)[b"set-cookie"].split(b";", 1)[0])]
        status, _, listing = await asgi_full(built.app, "GET", "/exports", headers=cookie)
        assert status == 200 and SHAPE.encode() not in listing
        link = "/exports/" + listing.split(b'href="/exports/', 1)[1].split(b'"', 1)[0].decode()
        later.write_bytes(b"a newer export")  # now first in the list
        status, _, payload = await asgi_full(built.app, "GET", link, headers=cookie)
        assert status == 200 and payload == wanted

    try:
        asyncio.run(play())
    finally:
        stored.unlink(missing_ok=True)
        later.unlink(missing_ok=True)
    assert SHAPE not in caplog.text

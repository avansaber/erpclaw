"""Key-shaped text at the boundaries of a card, a posting, and a held file."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import http.client
import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta
from io import StringIO
from logging.handlers import QueueHandler, QueueListener
from queue import Queue
from urllib.parse import quote, urlsplit

import httpx2
import pytest
import uvicorn
from alembic import command
from mcp import Client
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult
from sqlalchemy import delete, func, select
from sqlalchemy.exc import OperationalError

from erpclaw_books_server import due_work, page, tools
from erpclaw_books_server.app import build_app
from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE
from erpclaw_core import administration, approvals, credentials, db, door, files, models as m, uploads
from erpclaw_core.common import Refusal, audit, company_ctx, now
from erpclaw_core.migrate import config, upgrade
from erpclaw_core.plugins import REGISTRY
from bookdiff import assert_changes, snapshot
from file_samples import PDF
from move_in_support import hold_csv
from support.ports import free_port
from tests.books_server.test_books_server_helpers import asgi_full, build_open, meta, tool_payload
from tests.test_upload_route import _call, _settings, _sign_in

SHAPE = "".join(("sk-", "example" * 4))
# A made-up key block's two marks, each joined from two parts so that no line of this file holds a whole mark.
KEY_BEGIN = ("-----BEGIN "
             "PRIVATE KEY-----")
KEY_END = ("-----END "
           "PRIVATE KEY-----")
INVOICE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2"}]}


async def _raw_call(client, action, arguments, session_id, call_id):
    """Let a test resend the same request ID instead of minting a new one."""
    params = {"name": action, "arguments": arguments, "_meta": meta(session_id)}
    raw = await client.session._dispatcher.send_raw_request("tools/call", params, {"request_id": call_id})
    return tool_payload(CallToolResult.model_validate(raw))


def check_outputs(engine, caplog, *answers):
    assert credentials.check(SHAPE)
    assert SHAPE not in json.dumps(answers, default=str)
    assert SHAPE not in caplog.text
    with engine.connect() as conn:
        for table in (m.approval, m.operation_outcome, m.audit_log, m.upload, m.principal_session):
            for row in conn.execute(select(table)).mappings():
                assert SHAPE not in json.dumps(dict(row), default=str), table.name


def test_validation_field_name(engine, caplog):
    owner = door.person(engine)
    for value, code in [("extra", "invalid_field"), (3.5, "not_exact")]:
        reply = door.act(engine, "add_customer", {"name": "Ada", SHAPE: value}, owner)
        assert reply["kind"] == "refusal" and reply["code"] == code
        assert "field 2" in reply["field"] and "field 2" in reply["text"]
        check_outputs(engine, caplog, reply)


def test_unknown_tool_and_area_replay(engine, caplog):
    """The tool server withholds a reply that names a key-shaped tool or area, on first call and replay."""
    async def play():
        owner = door.person(engine)
        withheld = {"kind": "read", "text": credentials.WITHHELD}
        for settings, action, fields in (
            ({"tools": ("add_customer",)}, SHAPE, {}),
            ({"loader": True}, "load_tools", {"area": SHAPE}),
        ):
            built = build_open(engine, owner, **settings)
            async with Client(built.mcp_server, mode="legacy") as client:
                first = await _raw_call(client, action, fields, "s-screen", "unknown")
                replay = await _raw_call(client, action, fields, "s-screen", "unknown")
            assert first == replay == withheld
            assert len(built.store) == 0
            check_outputs(engine, caplog, first, replay)

        built = build_open(engine, owner)
        async with Client(built.mcp_server, mode="legacy") as client:
            args = {"metric": "receivables"}
            first = await _raw_call(client, "get_metric", args, "s-screen", "metric")
            replay = await _raw_call(client, "get_metric", args, "s-screen", "metric")
        assert first["kind"] == "read" and replay == first
        check_outputs(engine, caplog, first, replay)

    asyncio.run(play())


def test_key_shaped_principal_name_is_refused(engine):
    with engine.begin() as conn:
        cid = company_ctx(conn).company_id
        with pytest.raises(Refusal) as refused_name:
            administration.add_principal(conn, SHAPE, ["draft", "view"], [cid])
        assert refused_name.value.code == "credential_refused" and SHAPE not in str(refused_name.value)
        assert conn.scalar(select(m.principal.c.id).where(m.principal.c.name == SHAPE)) is None


@pytest.mark.postgres_only("more than one person in one books file")
def test_stored_delegate_name(engine, caplog):
    withheld = "Withheld (field 1)."
    owner = door.person(engine)
    with engine.begin() as conn:
        cid = company_ctx(conn).company_id
        administration.add_principal(conn, "Delegate", ["draft", "view"], [cid])
        administration.add_principal(conn, withheld, ["view"], [cid])
    delegate = door.person(engine, "Delegate")
    card = door.act(engine, "add_customer", {"name": "Elm Trading"}, delegate)
    assert card["kind"] == "card"

    async def play():
        built = build_app(engine, settings=_settings())
        cookies = await _sign_in(built.app, engine, "Delegate")
        owner_cookies = await _sign_in(built.app, engine, owner["name"])
        other_cookies = await _sign_in(built.app, engine, withheld)
        assert door.act(engine, "add_customer", {"name": "Maple Trading"}, owner)["kind"] == "card"
        status, payload, _ = await _call(built.app, "GET", "/api/waiting", cookies=owner_cookies)
        assert status == 200
        [shown] = json.loads(payload)["mine"]
        assert shown["fields"]["name"] == "Maple Trading"
        link = shown["link"]
        with engine.begin() as conn:
            code = administration.mint_sign_in_code(conn, "Delegate", owner["name"])
            administration.mint_sign_in_code(conn, "Delegate", owner["name"])
            conn.execute(m.principal.update().where(m.principal.c.id == delegate["id"]).values(name=SHAPE))
        status, signed_in, _ = await _call(built.app, "POST", "/api/sign-in",
                                           json.dumps({"name": SHAPE, "code": code}).encode(),
                                           headers={"User-Agent": SHAPE})
        assert status == 200 and json.loads(signed_in) == {"name": withheld}
        status, me, _ = await _call(built.app, "GET", "/api/me", cookies=cookies)
        assert status == 200 and json.loads(me) == {"name": withheld}
        for path in (link, "/waiting"):
            status, html, _ = await _call(built.app, "GET", path, cookies=cookies)
            assert status == 200 and f"Signed in as {withheld}".encode() in html and SHAPE.encode() not in html
        csrf = cookies["erpclaw_csrf"]
        status, batch, _ = await _call(built.app, "POST", "/api/waiting/yes", cookies=cookies,
                                       body=json.dumps({"csrf": csrf,
                                                        "cards": [{"token": SHAPE, "version": 1}]}).encode())
        [unknown] = json.loads(batch)["results"]
        assert status == 200 and unknown["outcome"] == "not_found"
        assert unknown["token"] == "Withheld (row 1, field 1)."
        status, declined, _ = await _call(built.app, "POST", f"/api/cards/{link.rsplit('/', 1)[-1]}/no",
                                          cookies=cookies, body=json.dumps({"csrf": csrf, "version": 1}).encode())
        assert status == 200 and json.loads(declined)["state"] == "declined"
        for viewer, receives_card in ((cookies, True), (other_cookies, False)):
            status, listing, _ = await _call(built.app, "GET", "/api/waiting", cookies=viewer)
            assert status == 200 and SHAPE.encode() not in listing
            assert any(entry["link"] == link for entry in json.loads(listing)["done"]) is receives_card
        check_outputs(engine, caplog, json.loads(batch), json.loads(declined))
        return built, cookies

    built, cookies = asyncio.run(play())
    waiting = door.waiting(engine, owner)
    assert not any(c["card_id"] == card["card_id"] for c in waiting)
    refused = door.act(engine, "add_customer", {"name": "Fir Trading"}, delegate)
    assert refused["code"] == "credential_refused"
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted" and "field" in posted["prepared_by"]
    with engine.begin() as conn:
        sessions = administration.list_sessions(conn, SHAPE)
        assert len(sessions) == 2 and all("Withheld (" in row["principal"] for row in sessions)
        assert {row["user_agent"] for row in sessions} == {"", withheld}
        assert set(conn.scalars(select(m.principal_session.c.user_agent).where(
            m.principal_session.c.principal_id == delegate["id"]))) == {"", withheld}
        administration.disable(conn, SHAPE)
        assert conn.scalar(select(m.principal.c.disabled).where(m.principal.c.id == delegate["id"])) is True
        assert conn.scalars(select(m.principal_session.c.ended_why).where(
            m.principal_session.c.principal_id == delegate["id"])).all() == ["disabled", "disabled"]
        assert conn.scalar(select(func.count()).select_from(m.principal_sign_in).where(
            m.principal_sign_in.c.principal_id == delegate["id"], m.principal_sign_in.c.used_at.is_(None))) == 0
        audits = dict(conn.execute(select(m.audit_log.c.action, m.audit_log.c.detail).where(
            m.audit_log.c.document_id == delegate["id"],
            m.audit_log.c.action.in_(["end_sessions", "cancel_sign_in_codes"]))).all())
        assert set(audits) == {"end_sessions", "cancel_sign_in_codes"}
        assert {json.loads(detail)["principal"] for detail in audits.values()} == {withheld}
    status, _, _ = asyncio.run(_call(built.app, "GET", "/api/me", cookies=cookies))
    assert status == 401
    check_outputs(engine, caplog, card, waiting, refused, posted)


def test_posted_ledger_name(engine, caplog):
    owner = door.person(engine)
    with engine.begin() as conn:
        conn.execute(m.account.update().where(m.account.c.number == "1200").values(name=SHAPE))
    card = door.act(engine, "create_invoice", INVOICE, owner)
    assert card["kind"] == "card"
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted"
    [debit] = [line for line in posted["ledger"][0]["lines"] if line["account"] == "1200"]
    assert "row" in debit["name"] and "field" in debit["name"]
    assert (debit["party"], debit["amount"]) == ("Acme Corporation", "56.00")
    check_outputs(engine, caplog, card, posted)
    # Old receipts may hold arbitrary prose, even when the posting itself is sound.
    with engine.begin() as conn:
        outcome = m.operation_outcome
        where = outcome.c.approval_id == card["card_id"]
        kept = conn.scalar(select(outcome.c.result_json).where(where))
        stored = json.loads(kept)
        stored["text"] = f"Saved for {SHAPE} today."
        stored["data"]["remark"] = f"ref {SHAPE} kept"
        stored["data"]["only"] = SHAPE
        conn.execute(outcome.update().where(where).values(result_json=json.dumps(stored)))
    before = snapshot(engine)
    repeated = door.approve(engine, card["card_id"], card["digest"], owner)
    assert_changes(before, snapshot(engine), {})
    assert repeated["kind"] == "posted" and repeated["text"] == "Saved for  today."
    assert repeated["data"]["number"] == posted["data"]["number"] and repeated["data"]["remark"] == "ref  kept"
    assert repeated["data"]["only"].startswith("Withheld (field ")
    assert repeated["ledger"] == []
    with engine.begin() as conn:  # take the planted row back out before every row is read
        conn.execute(outcome.update().where(where).values(result_json=kept))
    check_outputs(engine, caplog, repeated)


def test_refusal_storage_and_replay(engine, caplog, monkeypatch):
    owner = door.person(engine)
    contract = REGISTRY.contracts["add_customer"]
    commit = contract.commit
    logger = logging.getLogger("erpclaw.test.commit")

    def unsafe_audit(ctx, inp, key):
        result = commit(ctx, inp, key)
        logger.warning("Imported %s%s", SHAPE[:4], SHAPE[4:], extra={"detail": " ordinary"})
        logger.warning("Imported a customer: ",
                       extra={"detail": SHAPE, "api_key": ["-".join(("opaque", "log", "value"))]})
        logger.warning("Imported %s", SHAPE[:4], extra={"detail": SHAPE[4:]})
        audit(ctx, "add_customer", detail={"row": [SHAPE]})
        return result

    monkeypatch.setattr(contract, "commit", unsafe_audit)
    rendered = StringIO()
    handler = logging.StreamHandler(rendered)
    handler.setFormatter(logging.Formatter("%(message)s%(detail)s"))
    queue = Queue()
    producer = QueueHandler(queue)
    listener = QueueListener(queue, handler)
    logger.addHandler(producer)

    async def reject_and_replay():
        built = build_app(engine, settings=_settings(link_request="off"), person_resolver=lambda ctx: owner)
        cookies = await _sign_in(built.app, engine, owner["name"])
        async with Client(built.mcp_server, mode="legacy") as client:
            args = {"name": "Spruce Trading"}
            offered = await _raw_call(client, contract.name, args, "s-screen", "screen-refusal")
            assert offered["kind"] == "card_waits"
            status, waiting, _ = await _call(built.app, "GET", "/api/waiting", cookies=cookies)
            assert status == 200
            [shown] = json.loads(waiting)["mine"]
            path = f"/api/cards/{shown['link'].rsplit('/', 1)[-1]}/yes"
            body = json.dumps({"csrf": cookies["erpclaw_csrf"], "version": shown["version"]}).encode()
            status, first, _ = await _call(built.app, "POST", path, body, cookies=cookies)
            assert status == 200 and json.loads(first)["state"] == "refused"
            assert "Withheld (row 1)." in json.loads(first)["text"]
            before = snapshot(engine)
            status, repeated, _ = await _call(built.app, "POST", path, body, cookies=cookies)
            assert status == 200 and json.loads(repeated)["state"] == "refused"
            assert json.loads(repeated)["text"] == json.loads(first)["text"]
            replay = await _raw_call(client, contract.name, args, "s-screen", "screen-refusal")
            assert replay["kind"] == "refusal" and replay["code"] == "credential_refused"
            assert replay["text"] == json.loads(repeated)["text"]
            after = snapshot(engine)
            # Reading the signed-in session refreshes its idle timer.
            before.pop("principal_session")
            after.pop("principal_session")
            assert_changes(before, after, {})
            check_outputs(engine, caplog, json.loads(first), json.loads(repeated), replay)
        return built.store.by_token(shown["link"].rsplit("/", 1)[-1], now())

    try:
        card = asyncio.run(reject_and_replay())
    finally:
        logger.removeHandler(producer)
        # Format the queued lines after the door has finished in its worker thread.
        listener.start()
        listener.stop()
    message, structured, _ = [r for r in caplog.records if r.name == logger.name]
    assert message.getMessage() == "Withheld (field 1)." and message.args == ()
    assert structured.getMessage() == "Imported a customer: " and structured.detail.startswith("Withheld (field ")
    assert structured.api_key.startswith("Withheld (field ")
    assert rendered.getvalue().splitlines() == [
        "Withheld (field 1). ordinary", f"Imported a customer: {structured.detail}", "Withheld (field 1)."]
    with engine.begin() as conn:
        assert not conn.scalar(select(func.count()).select_from(m.party).where(m.party.c.name == "Spruce Trading"))
        # Replay an older refusal with both ordinary prose and a key buried in its choices.
        legacy = json.dumps({"code": SHAPE, "text": "Old refusal wording", "options": [SHAPE]})
        conn.execute(m.operation_outcome.update().where(m.operation_outcome.c.approval_id == card.card_id)
                     .values(result_json=legacy))
    before = snapshot(engine)
    replay = door.approve(engine, card.card_id, card.digest, owner)
    assert_changes(before, snapshot(engine), {})
    assert replay["kind"] == "refusal" and replay["text"] == "Old refusal wording"
    assert replay["code"] == "refused" and replay["choices"] == [{"label": "Withheld (row 1)."}]
    assert SHAPE not in json.dumps(replay)
    # A decision without an operation outcome has a separate replay path.
    pending = door.act(engine, "add_customer", {"name": "Willow Trading"}, owner)
    door.decline(engine, pending["card_id"], owner, SHAPE)
    with engine.begin() as conn:
        decision = conn.scalar(select(m.approval.c.decision_json).where(m.approval.c.id == pending["card_id"]))
        assert SHAPE not in decision and "field" in json.loads(decision)["note"]
        old_decision = json.dumps({"status": "declined", "text": "Old refusal wording", "options": [SHAPE]})
        conn.execute(m.approval.update().where(m.approval.c.id == pending["card_id"])
                     .values(decision_json=old_decision))
    before = snapshot(engine)
    ended = door.approve(engine, pending["card_id"], pending["digest"], owner)
    assert_changes(before, snapshot(engine), {})
    assert ended["code"] == "declined" and ended["text"] == "Old refusal wording"
    assert SHAPE not in json.dumps(ended)
    assert SHAPE not in caplog.text


def test_upload_name_and_access_log(engine, caplog, monkeypatch):
    port = free_port()
    ordinary_name = 'packing"list.pdf'
    token = format(8, "043d")
    settings = _settings(open_page=True, open_token=token, port=port, listen=f"127.0.0.1:{port}",
                         public_url=f"http://127.0.0.1:{port}")
    app = build_app(engine, settings=settings)
    server = uvicorn.Server(uvicorn.Config(app.app, host="127.0.0.1", port=port, log_config=None))
    thread = threading.Thread(target=server.run)
    access = logging.getLogger("uvicorn.access")
    monkeypatch.setattr(access, "propagate", False)
    with caplog.at_level(logging.INFO, logger="uvicorn.access"):
        access.addHandler(caplog.handler)
        thread.start()
        try:
            end = time.monotonic() + 15
            while not server.started:
                assert thread.is_alive() and time.monotonic() < end
                time.sleep(0.02)
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            try:
                conn.request("POST", "/upload?name=" + quote(SHAPE + ".pdf"), PDF,
                             {"Cookie": f"{OPEN_TOKEN_COOKIE}={token}"})
                response = conn.getresponse()
                reply = json.loads(response.read())
                assert response.status == 400
                assert reply == {"error": "credential_refused", "text": credentials.CREDENTIAL_REFUSED}
                conn.request("POST", "/upload?name=" + ordinary_name, PDF,
                             {"Cookie": f"{OPEN_TOKEN_COOKIE}={token}"})
                ordinary = conn.getresponse()
                assert ordinary.status == 200
                accepted = json.loads(ordinary.read())
                assert (accepted["name"], accepted["media_type"]) == (ordinary_name, "application/pdf")
            finally:
                conn.close()
        finally:
            server.should_exit = True
            thread.join(15)
            access.removeHandler(caplog.handler)
        assert not thread.is_alive()
    access_records = [r for r in caplog.records if r.name == "uvicorn.access"]
    assert [r.args[-1] for r in access_records] == [400, 200]
    assert [r.args[2] for r in access_records] == ["/upload?file=1", "/upload?file=1"]
    assert SHAPE not in caplog.text
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        assert conn.scalars(select(m.upload.c.name)).all() == [ordinary_name]
        [held] = uploads.resolve(ctx, "owner", [ordinary_name])
        assert held["id"] == accepted["upload_id"]
        row, content = uploads.read(ctx, held["id"])
        assert row["name"] == ordinary_name and content == PDF
    check_outputs(engine, caplog, reply, accepted)


def _held_before_the_check(engine, person, name, data):
    """A held file whose bytes hold a key, as one kept before the hold refused it."""
    row = hold_csv(engine, person, name, b"Item,Price\nA,1\n")
    with engine.begin() as conn:
        company = company_ctx(conn).company_id
        uploads.holding_path(files.root_dir(conn), company, row["id"]).write_bytes(data)
        conn.execute(m.upload.update().where(m.upload.c.id == row["id"])
                     .values(size=len(data), sha256=hashlib.sha256(data).hexdigest()))
    return row


def test_move_in_held_cell_and_filename(engine, caplog):
    owner = door.person(engine)
    name = "items.csv"
    row = _held_before_the_check(engine, owner["name"], name, f"{SHAPE},{SHAPE}\nA,B\n".encode())
    fields = {"file": name, "source": "spreadsheet", "column_map": {"Item": "item", "Price": "price"}}
    refused = door.act(engine, "import_movein_items", fields, owner)
    assert refused["kind"] == "refusal" and refused["code"] == "credential_refused"
    assert refused["text"] == f"items.csv, row 1, column 1. {credentials.CREDENTIAL_REFUSED}"
    check_outputs(engine, caplog, refused)
    with engine.begin() as conn:
        conn.execute(m.upload.update().where(m.upload.c.id == row["id"]).values(name=SHAPE))
    before = snapshot(engine)
    missing = door.act(engine, "movein_file_header", {"file": "missing.csv"}, owner)
    assert_changes(before, snapshot(engine), {})
    assert missing["code"] == "upload_unknown" and missing["choices"] == [{"label": "Withheld (file 1)."}]
    assert SHAPE not in json.dumps(missing) and SHAPE not in caplog.text

    with engine.begin() as conn:
        uploads.consume(company_ctx(conn), row["id"])
    _held_before_the_check(engine, owner["name"], name, f"Item,Price\nCopper Wire,{SHAPE}\n".encode())
    before = snapshot(engine)
    refused = door.act(engine, "import_movein_items", fields, owner)
    assert_changes(before, snapshot(engine), {})
    assert refused["code"] == "credential_refused"
    assert refused["text"] == f"items.csv, row 2, column 2. {credentials.CREDENTIAL_REFUSED}"
    check_outputs(engine, caplog, refused)


def test_stored_list_assignment_in_tool_reply(engine, caplog):
    owner = door.person(engine)
    opaque = "-".join(("opaque", "stored", "example"))
    detail = {"api_key": [opaque]}
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        audit(ctx, "legacy_import", detail={"line": 1})
        conn.execute(m.audit_log.update().where(m.audit_log.c.action == "legacy_import")
                     .values(detail=json.dumps(detail)))
    assert credentials.check(json.dumps(detail)) == "password_assignment"

    async def play():
        built = build_open(engine, owner, tools=("list_audit",))
        async with Client(built.mcp_server, mode="legacy") as client:
            reply = await client.call_tool("list_audit", {"action": "legacy_import"}, meta=meta("s-list"))
        wire = reply.content[0].text
        assert tool_payload(reply) == {"kind": "read", "text": credentials.WITHHELD}
        assert opaque not in wire

    asyncio.run(play())
    shown = door.act(engine, "list_audit", {"action": "legacy_import"}, owner)
    assert shown["kind"] == "read" and shown["data"]["count"] == 1
    [row] = shown["data"]["rows"]
    position = "row 1, field 6, field 1"
    assert row["detail"] == {position: f"Withheld ({position})."}
    assert credentials.check(shown) is None and opaque not in json.dumps(shown, default=str)
    assert opaque not in caplog.text


def test_stored_expiring_item_in_daily_replies(engine, caplog, monkeypatch):
    from erpclaw_stock import expiry_watch
    from tests.stock_views.stock_view_helpers import company, make_item, make_supplier, make_warehouse, receive

    # Register the watch for this run using the declaration shipped by the stock module.
    stock = REGISTRY.plugins["stock"]
    monkeypatch.setattr(stock, "manifest", stock.manifest.model_copy(update=expiry_watch.DECLARES))
    cid = company(engine)
    make_warehouse(engine, cid, "Expiry Store", default=True)
    item = make_item(engine, cid, "Glass Jar", rate="5.00", method="fifo", lot_tracked=True)
    make_supplier(engine, cid, "Elm Bearing Foundry")
    receive(engine, cid, "Elm Bearing Foundry",
            [{"item": "Glass Jar", "quantity": "10", "rate": "5.00", "lot": "EDGE-1", "expiry": "2026-11-25"}],
            "2026-10-20", warehouse="Expiry Store")
    with engine.begin() as conn:
        conn.execute(m.item.update().where(m.item.c.id == item).values(name=SHAPE))
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-01")
    built = build_open(engine, door.person(engine), open_page=False, due_hour=0)

    async def play():
        state = due_work.DueWorkState()
        with caplog.at_level(logging.INFO, logger=due_work.__name__):
            notice = await due_work.run_tick(engine, built.settings, state, notify=due_work.log_chat_sender)
        line = notice["line"]
        assert notice["total"] >= 1 and "Withheld (row " in line
        assert state.last_chat == notice and notice["chat"] in caplog.text
        cookies = await _sign_in(built.app, engine, "owner")
        status, payload, _ = await _call(built.app, "GET", "/api/due-work", cookies=cookies)
        assert status == 200 and json.loads(payload) == {"line": line, "due": True}
        status, page, _ = await _call(built.app, "GET", "/waiting", cookies=cookies)
        assert status == 200 and line.encode() in page
        check_outputs(engine, caplog, notice, page.decode(), json.loads(payload))

    asyncio.run(play())


def test_scheduled_service_failure_with_stored_item(engine, caplog, monkeypatch):
    with engine.begin() as conn:
        conn.execute(m.item.update().where(m.item.c.name == "Copper Wire").values(name=SHAPE))

    def failed_service(ctx, inp):
        item = ctx.conn.scalar(select(m.item.c.name).where(m.item.c.name == SHAPE))
        raise OperationalError("SELECT name FROM item", {}, Exception(f"Could not read {item}"),
                               connection_invalidated=True)

    monkeypatch.setattr(REGISTRY.services["sales.due_work"], "fn", failed_service)
    state = due_work.DueWorkState()
    settings = _settings(due_hour=0)

    async def next_tick(delay):
        assert delay >= 0

    asyncio.run(due_work.run_daily_loop(engine, settings, state, sleep=next_tick, once=True))
    failures = [r for r in caplog.records if r.name == due_work.__name__ and r.levelno == logging.ERROR]
    # The late-start tick and the next scheduled tick each reached the failing service.
    assert len(failures) == 2
    for record in failures:
        assert record.getMessage() == "the daily due-work tick failed"
        assert record.exc_info is None and record.exc_text == "Withheld (field 1)."
    assert "Withheld (field 1)." in caplog.text
    assert state.last_chat is None
    check_outputs(engine, caplog)


def test_scheduled_app_error_with_stored_item(engine, caplog, monkeypatch):
    """An app's own unexpected error ends neither tick, and its words are not logged at all."""
    with engine.begin() as conn:
        conn.execute(m.item.update().where(m.item.c.name == "Copper Wire").values(name=SHAPE))

    def failed_service(ctx, inp):
        item = ctx.conn.scalar(select(m.item.c.name).where(m.item.c.name == SHAPE))
        raise ValueError(f"Could not read {item}")

    monkeypatch.setattr(REGISTRY.services["sales.due_work"], "fn", failed_service)
    state = due_work.DueWorkState()
    settings = _settings(due_hour=0)

    async def next_tick(delay):
        assert delay >= 0

    asyncio.run(due_work.run_daily_loop(engine, settings, state, sleep=next_tick, once=True))
    failures = [r for r in caplog.records if r.name == due_work.__name__ and r.levelno == logging.ERROR]
    assert len(failures) == 2
    for record in failures:
        assert record.getMessage().startswith("due-work read of sales.due_work failed (ValueError at ")
        assert record.exc_info is None and record.exc_text is None
    assert "Could not read" not in caplog.text
    check_outputs(engine, caplog)


def test_export_download_headers_and_first_open_redirect(engine, caplog):
    owner = door.person(engine)
    exported = door.act(engine, "export_books", {}, owner)
    original = db.data_root() / "exports" / exported["data"]["path"]
    stored = original.rename(original.with_name(SHAPE + ".zip"))
    wanted = stored.read_bytes()
    token = format(8, "043d")
    built = build_open(engine, owner, open_token=token)
    path = f"/exports/{stored.name}"

    async def play():
        status, headers, _ = await asgi_full(built.app, "GET", path, query=f"token={token}".encode())
        assert status == 302 and dict(headers)[b"location"] == b"/waiting"
        assert all(SHAPE.encode() not in value for _, value in headers)
        cookie = dict(headers)[b"set-cookie"].split(b";", 1)[0]
        status, headers, payload = await asgi_full(built.app, "GET", path, headers=[(b"cookie", cookie)])
        assert status == 200 and payload == wanted
        assert dict(headers)[b"content-disposition"] == b'attachment; filename=".zip"'
        assert dict(headers)[b"content-type"] == b"application/zip"
        assert all(SHAPE.encode() not in value for _, value in headers)
        check_outputs(engine, caplog)

    asyncio.run(play())


def test_invalid_field_location_without_fields(caplog):
    reply = door._invalid_field("add_customer", {"loc": (SHAPE,), "msg": f"bad {SHAPE}"})
    assert reply["field"] == "field 1" and SHAPE not in json.dumps(reply)
    nested = door._invalid_field("act", {"loc": ("items", SHAPE), "msg": "invalid"},
                                 fields={"items": [{}]})
    assert nested["field"] == "items.field 2" and SHAPE not in json.dumps(nested)
    assert SHAPE not in caplog.text


def test_add_person_refuses_key_shaped_name(engine, caplog):
    owner = door.person(engine)
    reply = door.act(engine, "add_person", {"name": SHAPE, "role": "viewer"}, owner)
    assert reply["kind"] == "refusal" and reply["code"] == "credential_refused"
    with engine.begin() as conn:
        cid = company_ctx(conn).company_id
        assert conn.scalar(select(m.principal.c.id).where(m.principal.c.name == SHAPE)) is None
        with pytest.raises(Refusal) as direct:
            administration.add_person(conn, SHAPE, "viewer", cid)
        assert direct.value.code == "credential_refused" and SHAPE not in str(direct.value)
        ctx = company_ctx(conn)
        inp = administration.AddPerson(name=SHAPE, role="viewer")
        with pytest.raises(Refusal) as previewed:
            administration.preview_add_person(ctx, inp)
        assert previewed.value.code == "credential_refused" and SHAPE not in str(previewed.value)
        with pytest.raises(Refusal) as committed:
            administration.commit_add_person(ctx, inp, "opaque-key")
        assert committed.value.code == "credential_refused" and SHAPE not in str(committed.value)
    check_outputs(engine, caplog, reply)


@pytest.mark.postgres_only("more than one person in one books file")
def test_add_person_keeps_a_clean_name(engine):
    with engine.begin() as conn:
        cid = company_ctx(conn).company_id
        pid = administration.add_person(conn, "Grace Example", "viewer", cid)
        assert conn.scalar(select(m.principal.c.name).where(m.principal.c.id == pid)) == "Grace Example"


def test_set_aside_title_and_refusal_are_screened(engine, caplog):
    owner = door.person(engine)
    conversation = "conv-key-screen"
    with engine.begin() as conn:
        cid = company_ctx(conn).company_id
    turn = approvals._activate(engine, conversation, cid, 1, "token-1")
    assert turn.status == "active"
    contract = REGISTRY.contracts["add_customer"]
    outcome = approvals.propose(engine, contract, {"name": "Rowan Trading"}, conversation,
                                principal=owner, request_card_token="token-1",
                                ownership_check=lambda _id: True)
    assert outcome.status == "card"
    with engine.begin() as conn:
        row = dict(conn.execute(select(m.approval).where(m.approval.c.id == outcome.approval_id)).mappings().one())
        stored_card = json.loads(row["card_json"])
        stored_card["title"] = SHAPE
        conn.execute(m.approval.update().where(m.approval.c.id == outcome.approval_id)
                     .values(card_json=json.dumps(stored_card)))
        row["card_json"] = json.dumps(stored_card)
    assert approvals._title(row) == "Withheld (card 1)."
    events = approvals.card_events(approvals.Outcome(
        "card", "t", outcome.approval_id, card=stored_card,
        data={"set_aside": {"approval_id": outcome.approval_id, "title": SHAPE}}))
    assert SHAPE not in json.dumps(events, default=str)
    assert "Withheld (card 1)." in events[0]["text"]
    refusal = Refusal(f"Pick a customer for {SHAPE}", "customer_unknown",
                      options=[SHAPE, "Clean Choice"], field="customer")
    aside = approvals.set_aside(engine, conversation, "token-1", outcome.approval_id,
                                f"Which customer? {SHAPE}", refusal, ownership_check=lambda _id: True)
    assert aside.status == "set_aside" and SHAPE not in json.dumps(aside, default=str)
    assert aside.data["title"] == "Withheld (card 1)."
    refused_events = approvals.card_events(approvals.Outcome(
        "superseded", f"Ended: {SHAPE}", outcome.approval_id))
    assert SHAPE not in json.dumps(refused_events, default=str)
    ended = approvals._ended(outcome.approval_id, refusal)
    assert SHAPE not in json.dumps(ended, default=str)
    assert ended.data["options"] == ["Withheld (row 1).", "Clean Choice"]
    assert ended.data["code"] == "customer_unknown"
    with engine.begin() as conn:
        decision = conn.scalar(select(m.approval.c.decision_json)
                               .where(m.approval.c.id == outcome.approval_id))
        assert SHAPE not in decision
        clean = dict(stored_card)
        clean["title"] = "Add a customer"
        conn.execute(m.approval.update().where(m.approval.c.id == outcome.approval_id)
                     .values(card_json=json.dumps(clean)))
    check_outputs(engine, caplog, events, refused_events, aside.text, ended.text)


def test_clean_refusal_replay_keeps_its_question(engine, caplog):
    owner = door.person(engine)
    card = door.act(engine, "add_customer", {"name": "Rowan Trading"}, owner)
    assert card["kind"] == "card"
    with engine.begin() as conn:
        row = conn.execute(select(m.approval).where(
            m.approval.c.id == card["card_id"])).mappings().one()
        outcome_row = {"key": row["operation_key"], "company_id": row["company_id"],
                       "approval_id": card["card_id"], "card_digest": row["digest"], "status": "refused",
                       "result_json": json.dumps(
                           {"code": "customer_unknown", "text": "Old refusal wording",
                            "options": ["Ada Example", "Grace Example"], "data": {"field": "customer"}}),
                       "committed_at": now()}
        conn.execute(m.operation_outcome.insert().values(**outcome_row))
        conn.execute(m.approval.update().where(m.approval.c.id == card["card_id"])
                     .values(status="consumed", approved_by=owner["id"], decided_at=now()))
    replay = door.approve(engine, card["card_id"], card["digest"], owner)
    assert replay["kind"] == "refusal" and replay["code"] == "customer_unknown"
    assert replay["text"] == "Old refusal wording"
    assert replay["choices"] == [{"label": "Ada Example"}, {"label": "Grace Example"}]
    with engine.begin() as conn:
        conn.execute(m.operation_outcome.update().where(
            m.operation_outcome.c.approval_id == card["card_id"])
            .values(result_json=json.dumps(
                {"code": SHAPE, "text": "Old refusal wording", "options": [SHAPE, "Clean Choice"],
                 "data": {"field": "customer"}})))
    replay = door.approve(engine, card["card_id"], card["digest"], owner)
    assert replay["code"] == "refused" and SHAPE not in json.dumps(replay)
    assert replay["choices"] == [{"label": "Withheld (row 1)."}, {"label": "Clean Choice"}]
    pending = door.act(engine, "add_customer", {"name": "Willow Trading"}, owner)
    assert pending["kind"] == "card"
    with engine.begin() as conn:
        conn.execute(m.approval.update().where(m.approval.c.id == pending["card_id"])
                     .values(status="superseded", decided_at=now(), decision_json=json.dumps(
                         {"status": "superseded", "text": "Old set-aside wording",
                          "code": "customer_unknown", "options": ["Ada Example"],
                          "data": {"field": "customer"}})))
    decided = door.approve(engine, pending["card_id"], pending["digest"], owner)
    assert decided["code"] == "customer_unknown"
    assert decided["choices"] == [{"label": "Ada Example"}]
    with engine.begin() as conn:
        conn.execute(m.approval.update().where(m.approval.c.id == pending["card_id"])
                     .values(decision_json=json.dumps(
                         {"status": "superseded", "text": "Old set-aside wording",
                          "code": "customer_unknown", "options": [SHAPE],
                          "data": {"field": "customer"}})))
    decided = door.approve(engine, pending["card_id"], pending["digest"], owner)
    assert SHAPE not in json.dumps(decided)
    assert decided["choices"] == [{"label": "Withheld (row 1)."}]
    with engine.begin() as conn:
        conn.execute(m.operation_outcome.update().where(
            m.operation_outcome.c.approval_id == card["card_id"])
            .values(result_json=json.dumps(
                {"code": "customer_unknown", "options": ["Ada Example"], "data": {"field": "customer"}})))
        conn.execute(m.approval.update().where(m.approval.c.id == pending["card_id"])
                     .values(decision_json=json.dumps(
                         {"status": "superseded", "code": "customer_unknown",
                          "options": ["Ada Example"], "data": {"field": "customer"}})))
    check_outputs(engine, caplog, replay, decided)


def test_legacy_upload_name_is_screened_at_the_uploads_boundary(engine, caplog):
    owner = door.person(engine)
    held_row = hold_csv(engine, owner["name"], "items.csv", b"Item,Price\nA,1\n")
    ordinary_row = hold_csv(engine, owner["name"], "ordinary.csv", b"Item,Price\nB,2\n")
    with engine.begin() as conn:
        conn.execute(m.upload.update().where(m.upload.c.id == held_row["id"]).values(name=SHAPE))
        conn.execute(m.upload.update().where(m.upload.c.id == ordinary_row["id"])
                     .values(name="contract.pdf"))
        ctx = company_ctx(conn)
        names = {row["id"]: row["name"] for row in uploads.held(ctx, owner["name"])}
        assert names[held_row["id"]] == "Withheld (file 1)."
        assert names[ordinary_row["id"]] == "contract.pdf"
        [picked] = uploads.resolve(ctx, owner["name"], ["contract.pdf"])
        assert picked["id"] == ordinary_row["id"]
        stored, content = uploads.read(ctx, held_row["id"])
        assert stored["name"] == "Withheld (file 1)." and content == b"Item,Price\nA,1\n"
        with pytest.raises(Refusal) as unknown:
            uploads.resolve(ctx, owner["name"], ["missing.csv"])
        assert SHAPE not in json.dumps(unknown.value.options)
        assert "Withheld (file 1)." in unknown.value.options
        uploads.consume(ctx, held_row["id"])
        uploads.consume(ctx, ordinary_row["id"])
        for sent in (SHAPE, f"contract {SHAPE}.pdf"):
            with pytest.raises(Refusal) as refused:
                uploads.hold(ctx, owner["name"], sent, PDF)
            assert refused.value.code == "credential_refused" and SHAPE not in str(refused.value)
        # A short value the hold accepts is still left out of the name it keeps.
        for sent, kept in (("token=ab.pdf", "Withheld (file 1)."), ("contract token=ab.pdf", "contract ")):
            row = uploads.hold(ctx, owner["name"], sent, PDF)
            assert row["name"] == kept
            uploads.consume(ctx, row["id"])
    check_outputs(engine, caplog, names, stored["name"])


def test_exports_routes_install_the_access_log_screen(engine, caplog, monkeypatch):
    owner = door.person(engine)
    exported = door.act(engine, "export_books", {}, owner)
    directory = db.data_root() / "exports"
    directory.mkdir(parents=True, exist_ok=True)
    stored = (directory / exported["data"]["path"]).rename(directory / (SHAPE + ".zip"))
    wanted = stored.read_bytes()
    clean_file = directory / "ordinary.zip"
    clean_file.write_bytes(b"ordinary zip")
    base = 1700000000
    os.utime(clean_file, (base, base))
    os.utime(stored, (base + 10, base + 10))
    access = logging.getLogger("uvicorn.access")
    access.filters = [item for item in access.filters if not isinstance(item, page._ScreenAccessLog)]
    page.exports_routes(engine, _settings())
    assert any(isinstance(item, page._ScreenAccessLog) for item in access.filters)
    port = free_port()
    token = format(8, "043d")
    settings = _settings(open_page=True, open_token=token, port=port, listen=f"127.0.0.1:{port}",
                         public_url=f"http://127.0.0.1:{port}")
    built = build_app(engine, settings=settings)
    server = uvicorn.Server(uvicorn.Config(built.app, host="127.0.0.1", port=port, log_config=None))
    thread = threading.Thread(target=server.run)
    monkeypatch.setattr(access, "propagate", False)
    pages = {}
    try:
        with caplog.at_level(logging.INFO, logger="uvicorn.access"):
            access.addHandler(caplog.handler)
            thread.start()
            try:
                end = time.monotonic() + 15
                while not server.started:
                    assert thread.is_alive() and time.monotonic() < end
                    time.sleep(0.02)
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                try:
                    headers = {"Cookie": f"{OPEN_TOKEN_COOKIE}={token}"}
                    conn.request("GET", "/exports/" + quote(SHAPE + ".zip"), headers=headers)
                    first = conn.getresponse()
                    pages["by_name"] = first.read()
                    assert first.status == 200 and pages["by_name"] == wanted
                    assert first.getheader("Content-Disposition") == 'attachment; filename=".zip"'
                    conn.request("GET", "/exports", headers=headers)
                    listing = conn.getresponse()
                    pages["list"] = listing.read()
                    assert listing.status == 200
                    conn.request("GET", "/exports/" + page._export_ref(SHAPE + ".zip"), headers=headers)
                    by_link = conn.getresponse()
                    pages["by_link"] = by_link.read()
                    assert by_link.status == 200 and pages["by_link"] == wanted
                finally:
                    conn.close()
            finally:
                server.should_exit = True
                thread.join(15)
                access.removeHandler(caplog.handler)
            assert not thread.is_alive()
    finally:
        stored.unlink(missing_ok=True)
        clean_file.unlink(missing_ok=True)
    assert SHAPE.encode() not in pages["list"]
    assert b">.zip</a>" in pages["list"]
    assert f'href="/exports/{page._export_ref(SHAPE + ".zip")}"'.encode() in pages["list"]
    assert b'href="/exports/ordinary.zip"' in pages["list"]
    for record in caplog.records:
        if record.name == "uvicorn.access":
            assert SHAPE not in record.getMessage()
            assert SHAPE not in json.dumps(record.args, default=str)
    check_outputs(engine, caplog, pages["list"].decode())


def test_card_title_fallback_and_event_fields_are_screened(caplog):
    assert approvals._title({"card_json": "{}", "contract": SHAPE}) == "Withheld (card 1)."
    assert approvals._title({"card_json": "{}", "contract": "add_customer"}) == "add customer"
    shaped = approvals.card_events(approvals.Outcome(
        "card", "t", SHAPE, card={"title": "Clean"}, digest=SHAPE,
        data={"replaces": SHAPE, "set_aside": {"title": "Clean title"}}))
    assert SHAPE not in json.dumps(shaped, default=str)
    assert shaped[1]["approval_id"] == "Withheld (card 1)."
    assert shaped[1]["digest"] == "Withheld (card 1)."
    assert shaped[1]["replaces"] == "Withheld (card 1)."
    clean = approvals.card_events(approvals.Outcome(
        "card", "t", "card-clean-id", card={"title": "Clean"}, digest="abc123",
        data={"replaces": "card-clean-id-2"}))
    assert clean[0]["approval_id"] == "card-clean-id" and clean[0]["digest"] == "abc123"
    assert clean[0]["replaces"] == "card-clean-id-2"
    refused = approvals.card_events(approvals.Outcome(SHAPE, f"Ended {SHAPE}", SHAPE))
    assert SHAPE not in json.dumps(refused, default=str)
    assert refused[0]["code"] == "Withheld (card 1)." and refused[0]["text"] == "Withheld (card 1)."
    reply = door._invalid_field(SHAPE, {"loc": ("name",), "msg": "invalid"})
    assert reply["action"] == "Withheld (field 1)." and SHAPE not in json.dumps(reply)
    assert SHAPE not in caplog.text


def test_principal_refusals_are_screened(engine, caplog):
    with engine.begin() as conn:
        cid = company_ctx(conn).company_id
        checks = [
            (lambda: administration._locked(conn, SHAPE), "no_principal"),
            (lambda: administration._check([SHAPE]), "bad_permission"),
            (lambda: administration.set_date_order(conn, cid, SHAPE), "bad_date_order"),
        ]
        for call, code in checks:
            with pytest.raises(Refusal) as caught:
                call()
            assert caught.value.code == code and SHAPE not in str(caught.value)
        clean_checks = [
            (lambda: administration._locked(conn, "No Such Person"), "No Such Person"),
            (lambda: administration._check(["bogus_permission"]), "bogus_permission"),
            (lambda: administration.set_date_order(conn, cid, "XYZ"), "XYZ"),
        ]
        for call, shown in clean_checks:
            with pytest.raises(Refusal) as caught:
                call()
            assert shown in str(caught.value)
    assert SHAPE not in caplog.text


@pytest.mark.postgres_only("more than one person in one books file")
def test_person_refusals_are_screened(engine, caplog):
    with engine.begin() as conn:
        cid = company_ctx(conn).company_id
        with pytest.raises(Refusal) as caught:
            administration.add_person(conn, "Deniz Example", SHAPE, cid)
        assert caught.value.code == "invalid_field" and SHAPE not in str(caught.value)
        with pytest.raises(Refusal) as caught:
            administration.add_person(conn, "Deniz Example", "chief", cid)
        assert "chief" in str(caught.value)
        conn.execute(m.principal.insert().values(
            id="11111111-1111-1111-1111-111111111111", name=SHAPE, kind="person", disabled=True,
            grants_version=1, token_sha256=None, created_at=now()))
        with pytest.raises(Refusal) as disabled:
            administration.mint_sign_in_code(conn, SHAPE, "owner")
        assert disabled.value.code == "forbidden" and SHAPE not in str(disabled.value)
        conn.execute(m.principal.delete().where(m.principal.c.name == SHAPE))
    assert SHAPE not in caplog.text


def test_upload_person_and_path_messages_are_screened(engine, caplog):
    from pathlib import Path

    owner = door.person(engine)
    held_row = hold_csv(engine, owner["name"], "items.csv", b"Item,Price\nA,1\n")
    with engine.begin() as conn:
        conn.execute(m.upload.update().where(m.upload.c.id == held_row["id"])
                     .values(name="contract.pdf", person=SHAPE))
        ctx = company_ctx(conn)
        stored, content = uploads.read(ctx, held_row["id"])
        assert stored["name"] == "contract.pdf" and content == b"Item,Price\nA,1\n"
        assert stored["person"] == "Withheld (field 1)."
        uploads.consume(ctx, held_row["id"])
    valid = "22222222-2222-2222-2222-222222222222"
    for company_id, upload_id in ((SHAPE, valid), (valid, SHAPE)):
        with pytest.raises(Exception) as caught:
            uploads.holding_path(Path("/data"), company_id, upload_id)
        assert SHAPE not in str(caught.value) and "Withheld (field 1)." in str(caught.value)
    assert SHAPE not in caplog.text


def test_download_header_and_export_row_fields_are_screened(caplog):
    assert page._file_disposition("attachment", SHAPE + ".zip") == 'attachment; filename=".zip"'
    assert page._file_disposition("inline", SHAPE + ".zip") == 'inline; filename=".zip"'
    assert page._file_disposition("attachment", "ordinary.zip") == 'attachment; filename="ordinary.zip"'
    assert page._file_disposition("attachment", "café.zip").startswith("attachment; filename*=")
    listing = page._exports_html([
        {"name": "ordinary.zip", "size": SHAPE, "modified": SHAPE},
        {"name": SHAPE + ".zip", "size": 12, "modified": "2024-01-01"},
    ])
    assert SHAPE not in listing
    assert "ordinary.zip" in listing and "Withheld (file 1)." in listing
    assert f'href="/exports/{page._export_ref(SHAPE + ".zip")}"' in listing and ">.zip</a>" in listing
    assert SHAPE not in caplog.text


def test_strip_key_keeps_the_rest_of_the_text():
    assert credentials.strip_key("contract.pdf") == "contract.pdf"
    assert credentials.strip_key(SHAPE + ".pdf") == ".pdf"
    assert credentials.strip_key(f"contract {SHAPE}.pdf") == "contract .pdf"
    assert credentials.shown_text(SHAPE, "file 1") == "Withheld (file 1)."
    assert credentials.strip_keys({"rows": [f"a {SHAPE}", SHAPE], "total": "8.00"}) == {
        "rows": ["a ", "Withheld (row 2)."], "total": "8.00"}
    assert credentials.strip_key(f"Ended {SHAPE} badly") == "Ended  badly"
    assert credentials.strip_key("the password: hunter2 was typed") == "the "
    block = f"{KEY_BEGIN}\nabc def\n{KEY_END}"
    assert credentials.strip_key(f"before {block} after") == "before  after"
    assert credentials.strip_key(f"before {block.splitlines()[0]}\nabc") == "before "

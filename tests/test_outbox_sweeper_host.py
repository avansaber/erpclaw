"""The books server delivers queued mail itself while it runs.

Start the built server app and its sweeper runs on its own: mail queued
through the door is delivered with no approval after the queueing, a failed
delivery pass never breaks the server, and shutdown stops the sweeper.
Delivery goes to the mail folder through the real folder connector, as in
the page mail tests; only the sender stand-in is a test's own.
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from erpclaw_books_server.app import build_app
from erpclaw_books_server.settings import Settings
from erpclaw_core import approvals, door, models as m, outbox, plugins
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_core.plugins import REGISTRY
from erpclaw_email_folder import deliver_message as folder_deliver
from slot_support import replace_filler

INVOICE_EMAIL = {"customer": "Wayne Enterprises",
                 "items": [{"item": "Circuit Board", "quantity": "2"}],
                 "email": True}
INVOICE_PLAIN = {"customer": "Acme Corporation",
                 "items": [{"item": "Copper Wire", "quantity": "2"}]}


@pytest.fixture
def mail_ready(engine, monkeypatch):
    """The email plugin on with a stand-in sender; only the send_message
    filler is left for each test to choose, as in the page mail tests."""
    sender_id = new_id()
    with engine.begin() as conn:
        plugins.disable_plugin(conn, "email_folder")
        conn.execute(m.party.insert().values(
            id=sender_id, company_id=company_ctx(conn).company_id,
            kind="supplier", name="Approved Books",
            email="books@approved.example", city="reply@approved.example",
            city_key="reply@approved.example"))
    plugins.install_plugin(engine, "email")

    def message_sender(ctx):
        row = ctx.conn.execute(select(m.party).where(
            m.party.c.id == sender_id)).mappings().first()
        if row is None:
            raise Refusal("No email account is set up for this company.",
                          "no_email_sender")
        return outbox.SenderSnapshot(row["email"], row["name"], row["city"],
                                     ("party", sender_id))

    assert replace_filler(monkeypatch, "message_sender", message_sender) == "email"
    return SimpleNamespace(engine=engine, sender_id=sender_id)


def folder_send_message(settings, msg, mark_data):
    """The send_message slot, delivering through the real folder connector."""
    if not mark_data():
        return outbox.SendOutcome("before_data", "lost_ownership", None, "")
    detail = folder_deliver({"id": msg.id, "recipient": msg.recipient,
                             "subject": msg.subject, "body": msg.body})
    return outbox.SendOutcome("after_data", "accepted", None, detail)


def build(engine):
    """The built server app on open books with a fixed person."""
    owner = door.person(engine)
    settings = Settings(listen="127.0.0.1:8001", host="127.0.0.1", port=8001,
                        public_url="http://127.0.0.1:8001", tools=None,
                        link_request="auto", open_page=True, open_token="5" * 43)
    return build_app(engine, settings=settings, person_resolver=lambda ctx: owner)


def mail_files() -> list:
    folder = os.environ["ERPCLAW_MAIL_DIR"]
    if not os.path.isdir(folder):
        return []
    return sorted(name for name in os.listdir(folder) if name.endswith(".eml"))


def outbox_rows(engine) -> list:
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(m.outbox)).mappings()]


def queue_invoice_mail(engine, fields) -> object:
    """Approve one invoice card through the door; an email card queues its mail."""
    card = approvals.propose(engine, REGISTRY.contracts["create_invoice"], dict(fields))
    result = approvals.approve(engine, card.approval_id, card.digest)
    assert result.status == "committed", result
    return result


async def wait_for(predicate, timeout: float = 10.0, step: float = 0.02):
    deadline = time.monotonic() + timeout
    while True:
        if predicate():
            return
        if time.monotonic() >= deadline:
            raise TimeoutError("waited too long")
        await asyncio.sleep(step)


async def health_ok(app) -> bool:
    messages: list = []
    scope = {"type": "http", "http_version": "1.1", "method": "GET", "path": "/health",
             "raw_path": b"/health", "query_string": b"",
             "headers": [(b"host", b"127.0.0.1:8001"),
                         (b"cookie", f"erpclaw_open={'5' * 43}".encode())],
             "client": ("testclient", 50000), "server": ("testserver", 80)}

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    status = next(item["status"] for item in messages if item["type"] == "http.response.start")
    payload = b"".join(item.get("body", b"") for item in messages
                       if item["type"] == "http.response.body")
    return status == 200 and json.loads(payload.decode()) == {"ok": True}


def test_the_server_delivers_queued_mail_with_no_approval(engine, mail_ready, monkeypatch):
    async def scenario():
        replace_filler(monkeypatch, "send_message", folder_send_message)
        monkeypatch.setenv("ERPCLAW_OUTBOX_SWEEP_SECONDS", "0.05")
        built = build(engine)
        async with built.app.router.lifespan_context(built.app):
            # Queue the mail through the door after the server started, so
            # only a running sweeper can deliver it: no page approval, and
            # no card approval after the queueing, happens in this test.
            queue_invoice_mail(engine, INVOICE_EMAIL)
            await wait_for(lambda: mail_files())
            await asyncio.sleep(0.3)  # several more sweeps: still one file
            assert len(mail_files()) == 1
        rows = outbox_rows(engine)
        assert len(rows) == 1 and rows[0]["status"] == "accepted"
        assert rows[0]["recipient"] == "ap@wayne.example"

    asyncio.run(scenario())


def test_the_server_stops_the_sweeper_on_shutdown(engine, monkeypatch):
    async def scenario():
        monkeypatch.setenv("ERPCLAW_OUTBOX_SWEEP_SECONDS", "3600")
        built = build(engine)
        context = built.app.router.lifespan_context(built.app)
        await context.__aenter__()
        try:
            workers = [t for t in threading.enumerate() if t.name == "erpclaw-outbox"]
            assert len(workers) == 1 and workers[0].is_alive()
        finally:
            started = time.monotonic()
            await context.__aexit__(None, None, None)
            elapsed = time.monotonic() - started
        assert elapsed < 5, f"shutdown took {elapsed:.2f}s"
        assert [t for t in threading.enumerate()
                if t.name == "erpclaw-outbox" and t.is_alive()] == []

    asyncio.run(scenario())


def test_a_failed_pass_never_breaks_the_server(engine, mail_ready, monkeypatch):
    async def scenario():
        calls: list = []

        def crashing(eng):
            calls.append(1)
            raise RuntimeError("delivery is down")

        monkeypatch.setattr(outbox, "deliver_pending", crashing)
        monkeypatch.setenv("ERPCLAW_OUTBOX_SWEEP_SECONDS", "0.05")
        built = build(engine)
        async with built.app.router.lifespan_context(built.app):
            queue_invoice_mail(engine, INVOICE_EMAIL)
            await wait_for(lambda: len(calls) >= 2)
            assert mail_files() == []
            rows = outbox_rows(engine)
            assert len(rows) == 1 and rows[0]["status"] == "queued"
            assert await health_ok(built.app)
            # The next approval still posts while every delivery pass fails.
            queue_invoice_mail(engine, INVOICE_PLAIN)
            assert await health_ok(built.app)
            assert mail_files() == []

    asyncio.run(scenario())

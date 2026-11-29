"""An approval on the page delivers the waiting mail of these books.

With the mail plugin of the test set-up (mail to a folder): approving on the
page a card that leaves one waiting mail delivers it after the answer; a failed
delivery leaves the mail waiting while the approval stays posted; a decline
delivers nothing.
"""
from __future__ import annotations

import asyncio
import os
from email import message_from_binary_file
from types import SimpleNamespace

import pytest
from mcp import Client
from sqlalchemy import select

from erpclaw_core import door, models as m, outbox, plugins
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_email_folder import deliver_message as folder_deliver
from slot_support import replace_filler
from test_books_server_helpers import (INVOICE, Elicitation, asgi_json,
                                       build_open, meta, newest_card,
                                       tool_payload, wait_for)

INVOICE_EMAIL = {"customer": "Wayne Enterprises",
                 "items": [{"item": "Circuit Board", "quantity": "2"}],
                 "email": True}


@pytest.fixture
def mail_ready(engine, monkeypatch):
    """The email plugin on with a stand-in sender, as in test_sales_queued_email.

    Only the send_message filler is left for each test to choose.
    """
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


def mail_files() -> list:
    folder = os.environ["ERPCLAW_MAIL_DIR"]
    if not os.path.isdir(folder):
        return []
    return sorted(name for name in os.listdir(folder) if name.endswith(".eml"))


def mail_to(name: str) -> str:
    with open(os.path.join(os.environ["ERPCLAW_MAIL_DIR"], name), "rb") as handle:
        return message_from_binary_file(handle)["To"]


def outbox_rows(engine) -> list:
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(m.outbox)).mappings()]


def test_approve_on_page_delivers_waiting_mail(engine, mail_ready, monkeypatch):
    async def scenario():
        replace_filler(monkeypatch, "send_message", folder_send_message)
        owner = door.person(engine)
        built = build_open(engine, owner)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            task = asyncio.ensure_future(client.call_tool(
                "create_invoice", dict(INVOICE_EMAIL), meta=meta("s-mail")))
            await wait_for(lambda: elicit.requests)
            card = newest_card(built, "s-mail")
            assert card is not None and card.state == "waits"
            assert mail_files() == []
            status, answered = await asgi_json(
                built.app, "POST", f"/api/cards/{card.page_token}/yes",
                {"version": card.version})
            assert status == 200 and answered["state"] == "posted"
            assert answered["text"].endswith(" Email to ap@wayne.example queued.")
            result = await asyncio.wait_for(task, 15)
            assert tool_payload(result)["kind"] == "posted"
            files = mail_files()
            assert len(files) == 1
            assert mail_to(files[0]) == "ap@wayne.example"
        rows = outbox_rows(engine)
        assert len(rows) == 1 and rows[0]["status"] == "accepted"

    asyncio.run(scenario())


def test_failed_delivery_leaves_mail_waiting(engine, mail_ready, monkeypatch):
    async def scenario():
        def send_message(settings, msg, mark_data):
            raise ConnectionError("the mail server is down")

        replace_filler(monkeypatch, "send_message", send_message)
        owner = door.person(engine)
        built = build_open(engine, owner)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            task = asyncio.ensure_future(client.call_tool(
                "create_invoice", dict(INVOICE_EMAIL), meta=meta("s-mail-fail")))
            await wait_for(lambda: elicit.requests)
            card = newest_card(built, "s-mail-fail")
            status, answered = await asgi_json(
                built.app, "POST", f"/api/cards/{card.page_token}/yes",
                {"version": card.version})
            assert status == 200 and answered["state"] == "posted"
            assert " Email to ap@wayne.example queued." in answered["text"]
            result = await asyncio.wait_for(task, 15)
            assert tool_payload(result)["kind"] == "posted"
            assert mail_files() == []
        rows = outbox_rows(engine)
        assert len(rows) == 1 and rows[0]["status"] == "queued"

    asyncio.run(scenario())


def test_delivery_crash_keeps_approval_posted(engine, mail_ready, monkeypatch):
    async def scenario():
        def deliver_pending_crashed(eng):
            raise RuntimeError("delivery crashed")

        monkeypatch.setattr(outbox, "deliver_pending", deliver_pending_crashed)
        owner = door.person(engine)
        built = build_open(engine, owner)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            task = asyncio.ensure_future(client.call_tool(
                "create_invoice", dict(INVOICE_EMAIL), meta=meta("s-mail-crash")))
            await wait_for(lambda: elicit.requests)
            card = newest_card(built, "s-mail-crash")
            status, answered = await asgi_json(
                built.app, "POST", f"/api/cards/{card.page_token}/yes",
                {"version": card.version})
            assert status == 200 and answered["state"] == "posted"
            assert " Email to ap@wayne.example queued." in answered["text"]
            result = await asyncio.wait_for(task, 15)
            assert tool_payload(result)["kind"] == "posted"
            assert mail_files() == []
        rows = outbox_rows(engine)
        assert len(rows) == 1 and rows[0]["status"] == "queued"

    asyncio.run(scenario())


def test_decline_on_page_delivers_nothing(engine):
    async def scenario():
        sender = outbox.SenderSnapshot("books@example.test", "Books",
                                       "reply@example.test", None)
        with engine.begin() as conn:
            oid = outbox.enqueue(
                company_ctx(conn), "send_message", "customer@example.test",
                "Approved message", "The approved plain-text message.\n",
                None, sender=sender)
        owner = door.person(engine)
        built = build_open(engine, owner)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            task = asyncio.ensure_future(client.call_tool(
                "create_invoice", dict(INVOICE), meta=meta("s-mail-decline")))
            await wait_for(lambda: elicit.requests)
            card = newest_card(built, "s-mail-decline")
            status, answered = await asgi_json(
                built.app, "POST", f"/api/cards/{card.page_token}/no")
            assert status == 200 and answered["state"] == "declined"
            result = await asyncio.wait_for(task, 15)
            assert tool_payload(result)["kind"] == "declined"
            assert mail_files() == []
        rows = outbox_rows(engine)
        assert [r["id"] for r in rows] == [oid]
        assert rows[0]["status"] == "queued"

    asyncio.run(scenario())

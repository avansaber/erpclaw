"""Recent messages with their states, for the books they belong to.

The list_messages read lists this company's outbox rows newest first with
the recipient, subject, state and the owner words for the row. It never
carries a message body, and another company's messages are never listed.
"""
from __future__ import annotations

import pytest

import json

from sqlalchemy import select

from erpclaw_core import models as m, outbox
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.db import read_only
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.setup import create_company

SENDER = outbox.SenderSnapshot("books@example.test", "Company Books",
                               "reply@example.test", None)
BODY_MARKER = "the approved total is 125.00 USD"


def enqueue(engine, subject, company_name=None):
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_name=company_name) if company_name else company_ctx(conn)
        return outbox.enqueue(ctx, "send_message", "customer@example.test", subject,
                              f"Your invoice: {BODY_MARKER}.", new_id(), sender=SENDER)


def row(engine, oid):
    with engine.connect() as conn:
        return dict(conn.execute(select(m.outbox).where(m.outbox.c.id == oid)).mappings().one())


def read_messages(engine, company_name=None):
    contract = REGISTRY.contracts["list_messages"]
    with read_only(engine) as conn:
        ctx = company_ctx(conn, company_name=company_name) if company_name else company_ctx(conn)
        return contract.run(ctx, contract.input_model())


def test_the_read_lists_states(engine):
    accepted_id = enqueue(engine, "Invoice on its way")
    outbox.deliver_pending(engine)
    failed_id = enqueue(engine, "Invoice that did not go")
    with engine.begin() as conn:
        conn.execute(m.outbox.update().where(m.outbox.c.id == failed_id).values(
            status="failed", detail="the mail server refused the recipient address (550)"))

    result = read_messages(engine)
    by_id = {message["id"]: message for message in result.data["messages"]}
    assert accepted_id in by_id and failed_id in by_id
    # Newest first: the later message leads the list.
    assert [message["id"] for message in result.data["messages"][:2]] == [failed_id, accepted_id]

    accepted = by_id[accepted_id]
    assert accepted["recipient"] == "customer@example.test"
    assert accepted["subject"] == "Invoice on its way"
    assert accepted["status"] == "accepted" and accepted["state"] == "accepted"
    assert accepted["text"] == outbox.owner_text(row(engine, accepted_id))
    assert "mail folder" in accepted["text"]

    failed = by_id[failed_id]
    assert failed["subject"] == "Invoice that did not go"
    assert failed["status"] == "failed" and failed["state"] == "failed"
    assert failed["text"] == outbox.owner_text(row(engine, failed_id))
    assert failed["text"].startswith("Not sent:")

    for message in (accepted, failed):
        assert "body" not in message
    assert BODY_MARKER not in result.text
    assert BODY_MARKER not in json.dumps(result.data)


@pytest.mark.postgres_only(reason="needs a second company in the same books; SQLite books hold one company")
def test_the_read_shows_only_these_books(engine):
    own_id = enqueue(engine, "These books message")
    create_company(engine, "Other Books")
    other_id = enqueue(engine, "Other books message", company_name="Other Books")

    result = read_messages(engine, company_name="Stark Manufacturing")
    ids = {message["id"] for message in result.data["messages"]}
    assert own_id in ids and other_id not in ids
    assert "Other books message" not in result.text

    other = read_messages(engine, company_name="Other Books")
    other_ids = {message["id"] for message in other.data["messages"]}
    assert other_id in other_ids and own_id not in other_ids
    assert "These books message" not in other.text

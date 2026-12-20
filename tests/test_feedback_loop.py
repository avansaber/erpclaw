"""The feedback loop through the door, on the demo books.

Feedback is off until the owner approves its consent card. While it is off, saving feedback and taking the feedback
file are both refused. The owner's card writes a live consent record in its own commit; the assistant then saves
feedback with its date, and the feedback file holds it. A withdraw card switches it off again: the capture and the
file refuse from then on, and the saved answers stay in the books. The loop never needs the export app, and its
file survives a backup round trip like every other stored file.

Covers tests 1 (refused while off), 2 (the card writes a live record, then one answer is saved),
3 (no file without consent), 4 (the loop with export off, and the backup round trip).
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from mcp import Client
from sqlalchemy import func, select

from erpclaw_core import administration, credentials, door, files, models as m, plugins
from erpclaw_core.common import company_ctx
from tests.books_server.test_books_server_helpers import build_open, meta, tool_payload

from test_backup import _open, _target, restored_databases  # noqa: F401  (removes each restored database)

TODAY = "2026-10-26"  # the suite's pinned business date

OFF_CAPTURE = ("Feedback is switched off for these books, so nothing was saved. "
               "The owner can switch it on with a card.")
OFF_FILE = "Feedback is switched off for these books, so there is no feedback file to take."
SENDS_NO_FEEDBACK_ITSELF = ("ERPClaw itself sends no feedback anywhere. What you send in chat goes to the model's provider. "
                            "If you ask for the file there, the provider can see it unless the app's key check withholds the reply.")
CONSENT_WORDS = [
    "Feedback helps us improve the app. It stays off until you approve this card.",
    "When it is on, the assistant saves the feedback you give, with its date, in these books. "
    "Nothing else is collected.",
    "When the app makes the file, it masks keys, passwords, ids, amounts, mail addresses, phone numbers and links "
    "in the shapes it knows, and the names of this company, its customers, suppliers, items and people written "
    "exactly as these books hold them,",
    "except the owner principal's name and names under two letters. Other text stays, so read the file before you "
    "send it.",
    "The key shapes include Stripe live secret keys, Stripe live restricted keys, Stripe webhook signing "
    "secrets, Google AIza API keys, Anthropic API keys, GitLab access tokens and Hugging Face access "
    "tokens. The scan can mask a whole answer.",
    SENDS_NO_FEEDBACK_ITSELF + " You download the feedback file on the books page. You choose whether to send the "
    "file to us.",
    "We use what you send to improve the app only, never to train AI models.",
    "You can switch feedback off at any time with a card. Your saved feedback stays in these books; "
    "a file you already sent can't be recalled.",
    "Nothing is posted.",
]
FILE_WORDS = ("This is the feedback file. When the app makes the file, it masks keys, passwords, ids, amounts, mail "
              "addresses, phone numbers and links in the shapes it knows, and the names of the company, its customers, "
              "suppliers, items and people written exactly as these books hold them, except the owner principal's name "
              "and names under two letters; other text stays. The key shapes include Stripe live secret keys, Stripe "
              "live restricted keys, Stripe webhook signing secrets, Google AIza API keys, Anthropic API keys, GitLab "
              "access tokens and Hugging Face access tokens. The scan can mask a whole answer. The owner downloads it "
              "on the books page at /feedback/file, reads it and decides whether to send it.")
FILE_DESCRIPTION = ("Give the feedback file: the saved feedback after its scan, which takes out keys, passwords, ids, "
                    "amounts, mail addresses, phone numbers and links in the shapes it knows and the names of the "
                    "company, its customers, suppliers, items and people written exactly as the books hold them "
                    "(except the owner principal's name and names under two letters), for the owner to "
                    "read, download and send.")
WITHDRAW_WORDS = [
    "The assistant stops saving feedback, and the feedback file can't be taken from now on.",
    "Your saved feedback stays in these books.",
    "A file you already sent can't be recalled.",
    "Nothing is posted.",
]


def _owner(engine) -> dict:
    return door.person(engine)


def _manager(engine) -> dict:
    """A manager: approves and posts, but holds no right to keys and consents."""
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, "Mia", administration.ROLES["manager"], [cid])
    return door.person(engine, "Mia")


def _card(engine, action: str, fields: dict, who: dict) -> dict:
    card = door.act(engine, action, fields, who)
    assert card["kind"] == "card", card
    return card


def _post(engine, card: dict, who: dict) -> dict:
    posted = door.approve(engine, card["card_id"], card["digest"], who)
    assert posted["kind"] == "posted", posted
    assert posted["ledger"] == []  # nothing here posts to the ledger or moves money
    return posted


def _switch_on(engine, owner) -> dict:
    return _post(engine, _card(engine, "consent_feedback", {}, owner), owner)


def _give(engine, who, answer: str) -> dict:
    return _post(engine, _card(engine, "give_feedback", {"answer": answer}, who), who)


def _take(engine, who) -> dict:
    read = door.act(engine, "get_feedback_file", {}, who)
    assert read["kind"] == "read", read
    return json.loads(read["data"]["content"])


def _refused(answer: dict, code: str, text: str) -> None:
    assert answer["kind"] == "refusal", answer
    assert (answer["code"], answer["text"]) == (code, text), answer


def _rows(engine, table) -> list[dict]:
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(table)).mappings()]


def _feedback_files(engine) -> int:
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(m.file_object).where(
            m.file_object.c.voucher_type == "feedback")).scalar_one()


def test_capture_and_file_refuse_while_off(engine):
    """Test 1: with no consent, the capture refuses at once and the file read refuses; withdrawing what was never
    given changes nothing."""
    owner = _owner(engine)
    _refused(door.act(engine, "give_feedback", {"answer": "The invoice card was clear."}, owner),
             "feedback_off", OFF_CAPTURE)
    _refused(door.act(engine, "get_feedback_file", {}, owner), "feedback_off", OFF_FILE)
    _refused(door.act(engine, "withdraw_feedback_consent", {}, owner), "feedback_off",
             "Feedback is already switched off for these books; nothing was changed.")
    with engine.connect() as conn:
        assert conn.execute(select(func.count()).select_from(m.feedback_consent)).scalar_one() == 0
        assert conn.execute(select(func.count()).select_from(m.feedback_answer)).scalar_one() == 0
    assert _feedback_files(engine) == 0


@pytest.mark.postgres_only("roles and grants")
def test_the_switch_card_writes_a_live_record(engine):
    """Test 2: the consent card shows the consent words and posts nothing; only the owner may approve it (a manager
    may not); approving writes one live record in the card's own commit. The file's read answers with the words of
    what the scan took out. The capture then stores one answer with its date, and the file holds it."""
    from erpclaw_core import feedback

    owner, manager = _owner(engine), _manager(engine)
    card = _card(engine, "consent_feedback", {}, manager)  # a manager may ask; the owner decides
    assert card["title"] == "Switch on feedback"
    assert [b["text"] for b in card["books"]] == CONSENT_WORDS
    assert all(b["amount"] is None for b in card["books"])
    assert card["approvable"] is False
    refused = door.approve(engine, card["card_id"], card["digest"], manager)
    assert refused["kind"] == "refusal" and refused["code"] == "forbidden", refused
    assert _rows(engine, m.feedback_consent) == []

    posted = _post(engine, card, owner)
    assert posted["text"] == (f"Switched feedback on. {SENDS_NO_FEEDBACK_ITSELF} You choose whether to send the "
                              "file to us.")
    [record] = _rows(engine, m.feedback_consent)
    assert record["status"] == "live" and record["consented_by"] == "owner"
    assert record["wording_version"] == feedback.WORDING_VERSION
    with engine.connect() as conn:
        approval = conn.execute(select(m.approval).where(m.approval.c.id == record["approval_id"])).mappings().one()
        assert (approval["contract"], approval["status"], approval["operation_key"]) == (
            "consent_feedback", "consumed", record["id"])
        assert feedback.live(conn, record["company_id"])["id"] == record["id"]
    _refused(door.act(engine, "consent_feedback", {}, owner), "feedback_on",
             "Feedback is already switched on for these books; nothing was changed.")
    assert _take(engine, owner)["answers"] == []
    # the read answers with the file and the words of what its scan took out; the read's description says the same
    read = door.act(engine, "get_feedback_file", {}, owner)
    assert (read["text"], read["data"]["path"]) == (FILE_WORDS, "/feedback/file"), read
    assert plugins.REGISTRY.contracts["get_feedback_file"].description == FILE_DESCRIPTION

    words = "The bill card asked for the supplier twice."
    card = _card(engine, "give_feedback", {"answer": words}, owner)
    assert card["title"] == "Save feedback"
    assert [(r["label"], r["value"]) for r in card["rows"] if r["label"] != "Company"] == [
        ("Feedback", words), ("In the file", words)]
    posted = _post(engine, card, owner)
    assert posted["text"] == "Saved your feedback in these books and in the feedback file."
    [answer] = _rows(engine, m.feedback_answer)
    assert (answer["answer"], answer["answered_on"].isoformat(), answer["consent_id"]) == (
        words, TODAY, record["id"])
    taken = _take(engine, owner)
    assert taken["answers"] == [{"date": TODAY, "answer": words}]
    assert (taken["format"], taken["training"]) == ("erpclaw-feedback/1", False)
    # the read of the file is the owner's: a manager without the right is refused, as for the download
    assert door.act(engine, "get_feedback_file", {}, manager)["code"] == "forbidden"

    async def read_in_chat():
        built = build_open(engine, owner, open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            async def take():
                return tool_payload(await client.call_tool("get_feedback_file", {}, meta=meta("feedback")))

            reply = await take()
            assert reply["text"] == FILE_WORDS
            assert json.loads(reply["data"]["content"]) == taken
            # The closing quote in the file makes the final label look like a password assignment.
            label = "The label ended with password:"
            _give(engine, owner, label)
            assert _take(engine, owner)["answers"][-1]["answer"] == label
            assert await take() == {"kind": "read", "text": credentials.WITHHELD}

    asyncio.run(read_in_chat())


def test_no_file_without_consent(engine):
    """Test 3: after the withdraw card, the file and the capture refuse; a capture card made while on and approved
    after the withdraw saves nothing; the answers saved before stay in the books."""
    owner = _owner(engine)
    _switch_on(engine, owner)
    _give(engine, owner, "The stock report was slow.")
    waiting = _card(engine, "give_feedback", {"answer": "The customer list is long."}, owner)

    card = _card(engine, "withdraw_feedback_consent", {}, owner)
    assert card["title"] == "Switch off feedback"
    assert [b["text"] for b in card["books"]] == WITHDRAW_WORDS
    posted = _post(engine, card, owner)
    assert posted["text"] == "Switched feedback off. Your saved feedback stays in these books."
    [record] = _rows(engine, m.feedback_consent)
    assert record["status"] == "withdrawn" and record["withdrawn_by"] == "owner"
    [event] = [row for row in _rows(engine, m.audit_log) if row["action"] == "withdraw_feedback_consent"
               and row["document_type"] == "feedback_consent"]
    assert (event["approval_id"], event["document_id"]) == (card["card_id"], record["id"])

    _refused(door.act(engine, "get_feedback_file", {}, owner), "feedback_off", OFF_FILE)
    _refused(door.act(engine, "give_feedback", {"answer": "One more thing."}, owner), "feedback_off", OFF_CAPTURE)
    late = door.approve(engine, waiting["card_id"], waiting["digest"], owner)
    assert late["kind"] == "refusal" and late["code"] == "feedback_off", late
    assert [a["answer"] for a in _rows(engine, m.feedback_answer)] == ["The stock report was slow."]

    # switched on again by a new card: a new record, and its file holds only what is saved under it
    _switch_on(engine, owner)
    assert sorted(r["status"] for r in _rows(engine, m.feedback_consent)) == ["live", "withdrawn"]
    assert _take(engine, owner)["answers"] == []


@pytest.mark.parametrize("previous_version", ["1", "2"])
def test_changed_consent_words_require_fresh_owner_approval(engine, monkeypatch, previous_version):
    """An approved grant belongs to its wording, on upgrade and downgrade."""
    from erpclaw_core import feedback

    owner = _owner(engine)
    previous_send = ("ERPClaw itself sends no feedback anywhere. What you type in this chat, and the feedback file "
                     "when you ask to see it here, go to the model's provider, as any chat does. You download the "
                     "feedback file on the books page. You choose whether to send the file to us.")
    with monkeypatch.context() as old:
        old.setattr(feedback, "WORDING_VERSION", previous_version)
        old.setitem(feedback.TEXT, "send", previous_send)
        scan = ("The feedback file's scan takes out keys, passwords, ids, amounts, mail addresses, phone numbers and "
                "links in the shapes it knows, and the names of this company, its customers, suppliers, items and people ")
        dropped = {"scan_keys"}
        if previous_version == "1":
            old.setitem(feedback.TEXT, "scan", scan + "as these books hold them. Other text stays, so read the file "
                        "before you send it.")
            dropped.add("scan_tail")
        else:
            old.setitem(feedback.TEXT, "scan", scan + "written exactly as these books hold them,")
        old.setattr(feedback, "CONSENT_WORDS", tuple(k for k in feedback.CONSENT_WORDS if k not in dropped))
        _switch_on(engine, owner)
        _give(engine, owner, "The home page was clear.")
        assert _take(engine, owner)["wording_version"] == previous_version

    _refused(door.act(engine, "get_feedback_file", {}, owner), "feedback_off", OFF_FILE)
    _refused(door.act(engine, "give_feedback", {"answer": "The list was clear."}, owner), "feedback_off", OFF_CAPTURE)
    card = _card(engine, "consent_feedback", {}, owner)
    assert [row["text"] for row in card["books"]] == CONSENT_WORDS
    assert [row["status"] for row in _rows(engine, m.feedback_consent)] == ["live"]
    _post(engine, card, owner)
    records = {row["wording_version"]: row for row in _rows(engine, m.feedback_consent)}
    previous = records[previous_version]
    assert previous["status"] == "withdrawn"
    renewed = records[feedback.WORDING_VERSION]
    assert renewed["status"] == "live"
    assert previous["withdrawn_key"] == renewed["id"]
    events = [row for row in _rows(engine, m.audit_log) if row["document_type"] == "feedback_consent"]
    assert all(row["action"] != feedback.WITHDRAW for row in events)
    [event] = [row for row in events if row["action"] == feedback.CONSENT and row["document_id"] == renewed["id"]]
    assert (event["approval_id"], event["actor"]) == (card["card_id"], "owner")
    assert json.loads(event["detail"]) == {"supersedes": previous["id"], "wording_version": feedback.WORDING_VERSION}
    assert _take(engine, owner)["answers"] == []
    assert [row["consent_id"] for row in _rows(engine, m.feedback_answer)] == [previous["id"]]
    _give(engine, owner, "The list was clear.")
    assert _take(engine, owner)["answers"] == [{"date": TODAY, "answer": "The list was clear."}]
    with monkeypatch.context() as old:
        old.setattr(feedback, "WORDING_VERSION", previous_version)
        _refused(door.act(engine, "get_feedback_file", {}, owner), "feedback_off", OFF_FILE)
        _refused(door.act(engine, "give_feedback", {"answer": "The list was clear."}, owner),
                 "feedback_off", OFF_CAPTURE)


@pytest.mark.postgres_only("created databases")
def test_the_loop_works_with_export_off(engine, tmp_path):
    """Test 4: with the export app switched off, the loop still switches on, saves feedback and gives its file,
    written and read through the core file store. A backup round trip keeps the file, the record and the answer."""
    owner = _owner(engine)
    with engine.begin() as conn:
        plugins.disable_plugin(conn, "export")
    assert door.act(engine, "export_books", {}, owner)["kind"] == "switch_on"
    source = Path(plugins.__file__).with_name("feedback.py").read_text()
    assert "erpclaw_export" not in source and "export_books" not in source

    _switch_on(engine, owner)
    _give(engine, owner, "Please show the due date on the card.")
    taken = _take(engine, owner)
    assert taken["answers"] == [{"date": TODAY, "answer": "Please show the due date on the card."}]

    with engine.connect() as conn:
        ctx = company_ctx(conn)
        row = conn.execute(select(m.file_object).where(m.file_object.c.voucher_type == "feedback")
                           .order_by(m.file_object.c.created_at.desc())).mappings().first()
        assert row["media_type"] == "application/json"
        stored = files.get(ctx, row["id"])
    assert json.loads(stored) == taken

    from erpclaw_core import backup as bk

    bk.backup(engine, tmp_path / "b")
    target = _target()
    bk.restore(tmp_path / "b", target)
    restored = _open(target)
    try:
        with restored.connect() as conn:
            assert files.get(company_ctx(conn), row["id"]) == stored
        assert [r["status"] for r in _rows(restored, m.feedback_consent)] == ["live"]
        assert [a["answer"] for a in _rows(restored, m.feedback_answer)] == ["Please show the due date on the card."]
        assert _take(restored, door.person(restored)) == taken
    finally:
        restored.dispose()

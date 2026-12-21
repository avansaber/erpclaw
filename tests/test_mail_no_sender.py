"""A mail approved with no sender never goes out from a sender the card did not show.

With only the Email to a folder app on, a mail card shows no sender. In the owner's own books that mail is not
sent: it says so, with the reason and the way out, and no document reads as sent because of it. Once the Email app
is on it is still not sent; emailing again makes a new card, and only that mail goes out.
"""
from __future__ import annotations

import datetime as dt
from unittest.mock import Mock

import pytest
from sqlalchemy import select

from erpclaw_core import door, outbox, plugins, setup
from erpclaw_core import models as m
from erpclaw_core import uploads as core_uploads
from erpclaw_core.common import company_ctx

from conftest import drop_everything, empty_books
from file_samples import PDF
from slot_support import replace_filler

CUSTOMER = "Acme Corporation"
TO = "ap@acme.example"
ITEM = "Copper Wire"
DAY = "2026-11-15"
FROM = "books@example.test"
SENDER = {"from_address": FROM, "display_name": "Company Books", "smtp_host": "smtp.example.test",
          "port": 587, "security": "starttls", "username": "books"}
SUPPLIER_TO = "billing@citypower.example"
REASON = "Not sent: it was approved with no sender"
WHY = "is not sent: it was approved with no sender"
WAY_OUT = "email it again with a new card"
CARD_NOTE = "This mail will not be sent: these books have no email sender."
SWITCH = "Switch off the Email to a folder app, switch on the Email app and set up its sender"
NO_APP = "No Email app is installed in these books"


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _books(monkeypatch, *, demo=False):
    """Books with one customer, one item and only the Email to a folder app on: the owner's own, or demo books."""
    from erpclaw_core import db

    eng = empty_books()
    setup.create_own_books(eng)
    if demo:  # the owner's own books refuse a test date, so only marked books set one
        monkeypatch.setenv("ERPCLAW_TODAY", DAY)
        db.mark_demo(eng, db.EVAL_MARK)
    else:
        monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    owner = door.person(eng)
    _play(eng, owner, "set_up_company", {"name": "Stark Manufacturing", "currency": "USD",
                                         "fiscal_year_start_month": 1, "date_order": "MDY", "time_zone": "UTC",
                                         "books_start": "2025-01-01"})
    _play(eng, owner, "add_customer", {"name": CUSTOMER, "email": TO})
    _play(eng, owner, "add_item", {"name": ITEM, "price": "28.00", "unit": "each", "kind": "service"})
    _play(eng, owner, "switch_on_plugin", {"plugin": "email_folder"})
    return eng, owner


def _close(eng):
    drop_everything(eng)
    eng.dispose()


def _invoice(eng, owner):
    _, posted = _play(eng, owner, "create_invoice",
                      {"customer": CUSTOMER, "items": [{"item": ITEM, "quantity": "2", "rate": "28.00"}]})
    return posted["data"]["number"]


def _quote(eng, owner):
    _, posted = _play(eng, owner, "create_estimate", {"customer": CUSTOMER, "items": [{"item": ITEM, "quantity": "2"}]})
    return posted["data"]["number"]


def _order(eng, owner):
    _play(eng, owner, "add_supplier", {"name": "City Power", "email": SUPPLIER_TO})
    _play(eng, owner, "add_item", {"name": "Bearing", "price": "28.00", "unit": "each", "kind": "stock"})
    _, posted = _play(eng, owner, "create_purchase_order",
                      {"supplier": "City Power", "delivery_date": "2030-11-20",
                       "lines": [{"item": "Bearing", "quantity": "4", "rate": "28.00"}]})
    return posted["data"]["number"]


MAILS = {  # action: the field naming the document, its maker, the answer's words for it and the recipient
    "email_invoice": ("invoice", _invoice, "invoice", TO),
    "email_estimate": ("estimate", _quote, "quote", TO),
    "email_purchase_order": ("order", _order, "purchase order", SUPPLIER_TO),
}


def _notes(card):
    return [r["value"] for r in card["rows"] if r["label"] == "Note"]


def _switch_to_email(eng, owner):
    _play(eng, owner, "switch_off_plugin", {"plugin": "email_folder"})
    _play(eng, owner, "switch_on_plugin", {"plugin": "email"})
    _play(eng, owner, "update_email_sender", SENDER)


def _mail_server(monkeypatch) -> list:
    """The Email app's connector replaced by one that records each mail it is handed and accepts it."""
    handed = []

    def send_message(settings, msg, mark_data):
        handed.append(msg)
        assert mark_data()
        return outbox.SendOutcome("after_data", "accepted", 250, "2.0.0 queued")

    replace_filler(monkeypatch, "send_message", send_message)
    return handed


def _no_network(monkeypatch) -> Mock:
    constructor = Mock(side_effect=AssertionError("no mail server may be reached"))
    monkeypatch.setattr("erpclaw_email.smtp.smtplib.SMTP", constructor)
    monkeypatch.setattr("erpclaw_email.smtp.smtplib.SMTP_SSL", constructor)
    return constructor


def _rows(eng):
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(m.outbox).order_by(m.outbox.c.created_at)).mappings()]


def _listed(eng, owner):
    answer = door.act(eng, "list_messages", {}, owner)
    return [message["text"] for message in answer["data"]["messages"]]


def test_approved_in_folder_mode_is_not_sent_once_email_is_on(monkeypatch):
    eng, owner = _books(monkeypatch)
    try:
        number = _invoice(eng, owner)
        card, _ = _play(eng, owner, "email_invoice", {"invoice": number})
        assert not [r for r in card["rows"] if "from" in r["label"].lower()]  # the card showed no sender
        outbox.deliver_pending(eng)
        _switch_to_email(eng, owner)
        connection = _no_network(monkeypatch)
        outbox.deliver_pending(eng)
        (row,) = _rows(eng)
        assert row["status"] == "failed", row
        assert outbox.owner_text(row).startswith(REASON) and WAY_OUT in outbox.owner_text(row)
        connection.assert_not_called()

        handed = _mail_server(monkeypatch)
        outbox.deliver_pending(eng)
        assert handed == []
        _play(eng, owner, "email_invoice", {"invoice": number})  # the way out: a new card
        outbox.deliver_pending(eng)
        outbox.deliver_pending(eng)
        assert [(msg.recipient, msg.from_address) for msg in handed] == [(TO, FROM)]  # once, from the shown setup
        assert [r["status"] for r in _rows(eng)] == ["failed", "accepted"]
    finally:
        _close(eng)


def test_own_books_show_the_mail_as_not_sent_before_any_email_app(monkeypatch):
    eng, owner = _books(monkeypatch)
    try:
        _play(eng, owner, "email_invoice", {"invoice": _invoice(eng, owner)})
        (text,) = _listed(eng, owner)
        assert text.startswith(REASON) and WAY_OUT in text, text
    finally:
        _close(eng)


@pytest.mark.parametrize("action", MAILS)
def test_the_answer_says_a_mail_that_cannot_go_out_is_not_sent(monkeypatch, action):
    field, make, words, to = MAILS[action]
    eng, owner = _books(monkeypatch)
    try:
        number = make(eng, owner)
        card, posted = _play(eng, owner, action, {field: number})
        text = posted["text"]
        assert text.startswith(f"{words.capitalize()} {number} to {to} {WHY}"), text
        assert WAY_OUT in text and "Queued" not in text, text
        again = door.approve(eng, card["card_id"], card["digest"], owner)  # the replay by operation key
        assert again["text"] == text, again
        assert len(_rows(eng)) == 1
    finally:
        _close(eng)


@pytest.mark.parametrize("action", MAILS)
def test_the_card_says_before_the_yes_that_the_mail_will_not_be_sent(monkeypatch, action):
    field, make, _, _ = MAILS[action]
    eng, owner = _books(monkeypatch)
    try:
        card = door.act(eng, action, {field: make(eng, owner)}, owner)
        (note,) = _notes(card)
        assert note.startswith(CARD_NOTE) and "email it again" in note, note
    finally:
        _close(eng)


@pytest.mark.parametrize("action", MAILS)
def test_demo_books_still_answer_queued(monkeypatch, action):
    field, make, words, to = MAILS[action]
    eng, owner = _books(monkeypatch, demo=True)
    try:
        number = make(eng, owner)
        card, posted = _play(eng, owner, action, {field: number})
        assert not [n for n in _notes(card) if "not" in n], card
        assert posted["text"] == f"Queued {words} {number} to {to}."
        assert door.approve(eng, card["card_id"], card["digest"], owner)["text"] == posted["text"]
    finally:
        _close(eng)


def test_a_sent_order_mailed_again_with_only_the_folder_app_says_not_sent(monkeypatch):
    eng, owner = _books(monkeypatch)
    try:
        number = _order(eng, owner)
        _switch_to_email(eng, owner)
        _mail_server(monkeypatch)
        _play(eng, owner, "email_purchase_order", {"order": number})
        _play(eng, owner, "switch_off_plugin", {"plugin": "email"})
        _play(eng, owner, "switch_on_plugin", {"plugin": "email_folder"})
        card, posted = _play(eng, owner, "email_purchase_order", {"order": number})
        (note,) = _notes(card)
        assert note.startswith(CARD_NOTE) and "marked sent" not in note, note
        assert WHY in posted["text"], posted
    finally:
        _close(eng)


def test_an_old_waiting_mail_in_own_books_fails_before_any_email_app(monkeypatch):
    """A row an earlier version left waiting, with only the folder app on."""
    eng, owner = _books(monkeypatch)
    try:
        _play(eng, owner, "email_invoice", {"invoice": _invoice(eng, owner)})
        with eng.begin() as conn:
            conn.execute(m.outbox.update().values(status="queued", detail=None))
        (done,) = outbox.deliver_pending(eng)
        (row,) = _rows(eng)
        assert row["status"] == "failed" and done["status"] == "failed", row
        assert done["text"].startswith(REASON) and WAY_OUT in done["text"], done
        assert outbox.deliver_pending(eng) == []
    finally:
        _close(eng)


def test_recurring_invoices_say_that_no_mail_goes_out(monkeypatch):
    eng, owner = _books(monkeypatch)
    try:
        fields = {"customer": CUSTOMER, "items": [{"item": ITEM, "quantity": "2", "rate": "28.00"}],
                  "unit": "month", "interval": 1, "submit": True, "email": True}
        card, posted = _play(eng, owner, "create_recurring_invoice", fields)
        assert any("No email goes out" in w for w in card["warnings"]), card
        assert "emailed to" not in posted["text"] and "are not emailed" in posted["text"], posted
        assert door.approve(eng, card["card_id"], card["digest"], owner)["text"] == posted["text"]
        schedule = posted["data"]["number"]

        change = door.act(eng, "change_recurring_invoice", {"recurring": schedule, "max_count": 3}, owner)
        assert any("No email goes out" in w for w in change["warnings"]), change

        card, _ = _play(eng, owner, "make_due_invoices", {})
        (head,) = [r["value"] for r in card["rows"] if r["label"] == "Invoice"]
        assert "email to" not in head and "email: not sent, no email sender" in head, head
        assert any("No email goes out" in w for w in card["warnings"]), card
        assert _rows(eng) == []
    finally:
        _close(eng)


def test_a_mail_still_waiting_with_no_sender_is_not_handed_to_the_mail_server(monkeypatch):
    """A row an earlier version left waiting, met by the Email app."""
    eng, owner = _books(monkeypatch)
    try:
        _play(eng, owner, "email_invoice", {"invoice": _invoice(eng, owner)})
        with eng.begin() as conn:
            conn.execute(m.outbox.update().values(status="queued", detail=None))
        _switch_to_email(eng, owner)
        handed = _mail_server(monkeypatch)
        outbox.deliver_pending(eng)
        (row,) = _rows(eng)
        assert handed == [] and row["status"] == "failed"
        assert outbox.owner_text(row).startswith(REASON)
    finally:
        _close(eng)


def test_demo_books_do_not_send_a_folder_mail_once_email_is_on(monkeypatch):
    """In demo and eval books a mail with no sender goes to the mail folder only, never to a mail server."""
    eng, owner = _books(monkeypatch, demo=True)
    try:
        _play(eng, owner, "email_invoice", {"invoice": _invoice(eng, owner)})
        assert _rows(eng)[0]["status"] == "queued"
        _switch_to_email(eng, owner)
        handed = _mail_server(monkeypatch)
        outbox.deliver_pending(eng)
        (row,) = _rows(eng)
        assert handed == [] and row["status"] == "failed"
        assert outbox.owner_text(row).startswith(REASON)
    finally:
        _close(eng)


def test_the_files_of_an_invoice_do_not_read_as_sent(monkeypatch):
    eng, owner = _books(monkeypatch)
    try:
        number = _invoice(eng, owner)
        with eng.begin() as conn:
            core_uploads.hold(company_ctx(conn), "owner", "contract.pdf", PDF)
        _play(eng, owner, "attach_files", {"document": number})
        _play(eng, owner, "email_invoice", {"invoice": number, "attach_pdf": False})
        text = door.act(eng, "list_attachments", {"document": number}, owner)["text"]
        assert "sent with" not in text, text
        assert f"not sent: Invoice {number} from Stark Manufacturing to {TO} (failed)" in text, text
    finally:
        _close(eng)


def test_a_purchase_order_is_not_marked_sent_by_a_mail_that_cannot_go_out(monkeypatch):
    from erpclaw_core.db import metadata

    eng, owner = _books(monkeypatch)
    try:
        _play(eng, owner, "add_supplier", {"name": "City Power", "email": "billing@citypower.example"})
        _play(eng, owner, "add_item", {"name": "Bearing", "price": "28.00", "unit": "each", "kind": "stock"})
        _, posted = _play(eng, owner, "create_purchase_order",
                          {"supplier": "City Power", "delivery_date": "2026-11-20",
                           "lines": [{"item": "Bearing", "quantity": "4", "rate": "28.00"}]})
        number = posted["data"]["number"]
        table = metadata.tables["purchase_order"]

        def state():
            with eng.connect() as conn:
                return dict(conn.execute(select(table.c.status, table.c.sent_at).where(
                    table.c.number == number)).mappings().one())

        before = state()
        card, _ = _play(eng, owner, "email_purchase_order", {"order": number})
        (note,) = [r["value"] for r in card["rows"] if r["label"] == "Note"]
        assert note.startswith(CARD_NOTE) and "The order is not marked sent." in note, note
        assert state() == before and before["sent_at"] is None
        _switch_to_email(eng, owner)
        handed = _mail_server(monkeypatch)
        outbox.deliver_pending(eng)
        assert handed == [] and state() == before

        card, _ = _play(eng, owner, "email_purchase_order", {"order": number})
        assert [r["value"] for r in card["rows"] if r["label"] == "Note"] == [
            "This first send moves the order to sent."]
        outbox.deliver_pending(eng)
        assert [msg.from_address for msg in handed] == [FROM]
        assert state()["sent_at"] is not None and state()["status"] == "sent"
    finally:
        _close(eng)


def _assert_reminder_refused(refused):
    """Refused before any card, naming the step that leads to a mail that goes out."""
    assert refused["kind"] == "refusal", refused
    assert "The reminder is not sent" in refused["text"], refused
    assert "switch_off_plugin" in str(refused) and "email_folder" in str(refused), refused


def test_a_reminder_that_cannot_go_out_is_not_recorded_as_sent(monkeypatch):
    from erpclaw_sales.reminders import reminder

    eng, owner = _books(monkeypatch)
    try:
        number = _invoice(eng, owner)

        def records():
            with eng.connect() as conn:
                return conn.execute(select(reminder.c.state)).scalars().all()

        refused = door.act(eng, "send_payment_reminder", {"invoice": number}, owner)
        _assert_reminder_refused(refused)
        assert records() == [] and _rows(eng) == []

        _switch_to_email(eng, owner)
        handed = _mail_server(monkeypatch)
        _play(eng, owner, "send_payment_reminder", {"invoice": number})
        outbox.deliver_pending(eng)
        assert records() == ["sent"] and len(handed) == 1
    finally:
        _close(eng)


def test_due_reminders_that_cannot_go_out_stay_due(monkeypatch):
    from erpclaw_sales.reminders import reminder

    eng, owner = _books(monkeypatch)
    try:
        _invoice(eng, owner)
        _play(eng, owner, "set_reminder_plan", {"steps": [1]})
        later = dt.date.today() + dt.timedelta(days=90)  # own books take no test date, so move the clock
        monkeypatch.setattr("erpclaw_core.common.company_today", lambda time_zone: later)
        for _ in range(2):  # refused, and due again the next time
            _assert_reminder_refused(door.act(eng, "send_due_reminders", {}, owner))
        with eng.connect() as conn:
            assert conn.execute(select(reminder.c.id)).first() is None
        assert _rows(eng) == []
    finally:
        _close(eng)


def test_the_connector_itself_refuses_a_mail_with_no_sender(monkeypatch):
    from erpclaw_email.smtp import send_message

    connection = _no_network(monkeypatch)
    msg = outbox.OutboundMessage(id="o-1", company_id="00000000-0000-4000-8000-000000000001",
                                 message_id="<o-1@example.test>", recipient=TO, from_address=None, from_name=None,
                                 reply_to=None, subject="Invoice", body="Text")
    settings, mark = Mock(), Mock()
    result = send_message(settings, msg, mark, password=Mock())
    assert (result.stage, result.kind, result.reason) == ("before_data", "permanent", "no_sender")
    connection.assert_not_called()
    settings.one.assert_not_called()
    mark.assert_not_called()


RECURRING = {"customer": CUSTOMER, "items": [{"item": ITEM, "quantity": "2", "rate": "28.00"}],
             "unit": "month", "interval": 1, "submit": True, "email": True}


def _way_out_texts(eng, owner) -> dict:
    """Every text that says how to get a mail sent: the three mail cards, their answers and listed messages, and
    the cards and answers of a recurring invoice."""
    texts = {}
    for action, (field, make, _, _) in MAILS.items():
        card, posted = _play(eng, owner, action, {field: make(eng, owner)})
        (texts[f"{action} card"],) = _notes(card)
        texts[f"{action} answer"] = posted["text"]
    texts.update({f"message {n}": text for n, text in enumerate(_listed(eng, owner))})
    card, posted = _play(eng, owner, "create_recurring_invoice", RECURRING)
    (texts["create card"],) = [w for w in card["warnings"] if "No email goes out" in w]
    texts["create answer"] = posted["text"]
    change = door.act(eng, "change_recurring_invoice",
                      {"recurring": posted["data"]["number"], "max_count": 3}, owner)
    (texts["change card"],) = [w for w in change["warnings"] if "No email goes out" in w]
    card, posted = _play(eng, owner, "make_due_invoices", {})
    (texts["run card"],) = [w for w in card["warnings"] if "No email goes out" in w]
    texts["run answer"] = posted["text"]
    return texts


def test_every_way_out_switches_the_folder_app_off_first(monkeypatch):
    eng, owner = _books(monkeypatch)
    try:
        for where, text in _way_out_texts(eng, owner).items():
            assert SWITCH in text and "email_folder" not in text, (where, text)
    finally:
        _close(eng)


def test_books_with_no_email_app_say_that_none_is_installed(monkeypatch):
    eng, owner = _books(monkeypatch)
    try:
        with eng.begin() as conn:
            conn.execute(m.plugin_install.delete().where(m.plugin_install.c.name == "email"))
        for where, text in _way_out_texts(eng, owner).items():
            assert NO_APP in text and "witch" not in text, (where, text)
    finally:
        _close(eng)


def test_with_the_email_app_on_and_no_sender_only_the_sender_is_asked_for(monkeypatch):
    eng, owner = _books(monkeypatch)
    try:
        _play(eng, owner, "switch_off_plugin", {"plugin": "email_folder"})
        _play(eng, owner, "switch_on_plugin", {"plugin": "email"})
        card, posted = _play(eng, owner, "create_recurring_invoice", RECURRING)
        (warning,) = [w for w in card["warnings"] if "No email goes out" in w]
        for text in (warning, posted["text"]):
            assert "Set up the Email app's sender" in text and "folder" not in text, text
    finally:
        _close(eng)


def test_a_mail_that_fails_with_the_email_app_on_does_not_ask_to_switch_apps(monkeypatch):
    eng, owner = _books(monkeypatch)
    try:
        _play(eng, owner, "email_invoice", {"invoice": _invoice(eng, owner)})
        with eng.begin() as conn:
            conn.execute(m.outbox.update().values(status="queued", detail=None))
        _switch_to_email(eng, owner)
        _mail_server(monkeypatch)
        outbox.deliver_pending(eng)
        (text,) = _listed(eng, owner)
        assert text.startswith(REASON) and "Email it again with a new card" in text, text
        assert "witch" not in text, text
    finally:
        _close(eng)


@pytest.mark.parametrize("demo", [False, True], ids=["own", "demo"])
def test_a_draft_schedule_does_not_say_that_it_emails(monkeypatch, demo):
    eng, owner = _books(monkeypatch, demo=demo)
    try:
        card, posted = _play(eng, owner, "create_recurring_invoice", {**RECURRING, "submit": False})
        assert "emailed to" not in posted["text"] and "Drafts are not emailed." in posted["text"], posted
        assert door.approve(eng, card["card_id"], card["digest"], owner)["text"] == posted["text"]
        change = door.act(eng, "change_recurring_invoice",
                          {"recurring": posted["data"]["number"], "max_count": 3}, owner)
        assert any("Drafts are not emailed" in w for w in change["warnings"]), change
    finally:
        _close(eng)


@pytest.mark.parametrize("demo", [False, True], ids=["own", "demo"])
def test_the_answer_after_a_recurring_run_says_when_no_mail_went_out(monkeypatch, demo):
    eng, owner = _books(monkeypatch, demo=demo)
    try:
        _play(eng, owner, "create_recurring_invoice", RECURRING)
        _, posted = _play(eng, owner, "make_due_invoices", {})
        assert posted["text"].startswith("Made 1 invoice: "), posted
        assert ("No email went out" in posted["text"]) is not demo, posted
        assert len(_rows(eng)) == (1 if demo else 0)
    finally:
        _close(eng)


@pytest.mark.parametrize("action", MAILS)
def test_the_answer_looked_up_by_operation_key_says_not_sent(monkeypatch, action):
    field, make, _, _ = MAILS[action]
    eng, owner = _books(monkeypatch)
    try:
        _, posted = _play(eng, owner, action, {field: make(eng, owner)})
        (row,) = _rows(eng)
        with eng.connect() as conn:
            found = plugins.REGISTRY.contracts[action].find_by_operation_key(company_ctx(conn), row["operation_key"])
        assert WHY in found.text and found.text == posted["text"], found
    finally:
        _close(eng)

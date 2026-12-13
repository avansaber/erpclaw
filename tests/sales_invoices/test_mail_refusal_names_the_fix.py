"""When mail is not set up, the sales mail refusal names the action that fixes it.

Mail sends through the SMTP app `email` (with a saved sender) or the folder
app `email_folder`. The refusal stays `email_not_set_up` and names the fix:
the folder app to switch on when it is recorded and off, the sender card
when `email` is on with no sender saved (the owner's card), and no action
when no mail app is installed in these books. Every sales sender answers the
same, through the door on the made-up books.
"""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from erpclaw_core import door, plugins
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_sales import reminders, send

NOT_SET_UP = "Email isn't set up."
NO_SENDER = ("Email isn't set up: the email sender is not saved. "
             "Only the owner can set up the email sender.")
NO_MAIL_APP = "Email isn't set up: no mail app is installed in these books."
CUSTOMER = "Mail Fix Test"


def _play(eng, owner, action, fields, monkeypatch, day="2026-11-15"):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _refuse(eng, owner, action, fields, monkeypatch, day="2026-11-15"):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    refused = door.act(eng, action, dict(fields), owner)
    assert refused["kind"] == "refusal", refused
    return refused


def _mail_apps(eng) -> dict:
    with eng.connect() as conn:
        return dict(conn.execute(select(m.plugin_install.c.name, m.plugin_install.c.status).where(
            m.plugin_install.c.name.in_(("email", "email_folder")))).all())


def _folder_off(eng) -> None:
    """The folder app recorded and off; the SMTP app not recorded, as in new books."""
    with eng.begin() as conn:
        plugins.disable_plugin(conn, "email_folder")
    assert _mail_apps(eng) == {"email_folder": "disabled"}


def _smtp_on_without_sender(eng) -> None:
    """The SMTP app on with no sender saved; the folder app off."""
    with eng.begin() as conn:
        plugins.disable_plugin(conn, "email_folder")
    plugins.install_plugin(eng, "email")
    assert _mail_apps(eng) == {"email": "installed", "email_folder": "disabled"}


def _no_mail_app(eng) -> None:
    with eng.begin() as conn:
        plugins.uninstall_plugin(conn, "email_folder")
    assert _mail_apps(eng) == {}


def _tool(eng, owner, name):
    return next((t for t in door.tools(eng, owner) if t["function"]["name"] == name), None)


def _switch_on_offer(eng, owner) -> list:
    tool = _tool(eng, owner, "switch_on_plugin")
    assert tool is not None
    return tool["function"]["parameters"]["properties"]["plugin"]["enum"]


def _invoice(eng, owner, monkeypatch, day="2026-11-01") -> str:
    """A submitted 56.00 invoice to a customer with an email address, due 30 days on."""
    posted = _play(eng, owner, "create_invoice",
                   {"customer": CUSTOMER, "items": [{"item": "Copper Wire", "quantity": "2",
                                                     "rate": "28.00"}]},
                   monkeypatch, day)
    return posted["data"]["number"]


def _customer(eng, owner, monkeypatch) -> None:
    _play(eng, owner, "add_customer", {"name": CUSTOMER, "email": "pay@mailfix.example"},
          monkeypatch, "2026-11-01")


def _assert_folder_named(refused) -> None:
    assert refused["code"] == "email_not_set_up"
    assert refused["text"] == NOT_SET_UP
    assert refused["next_action"] == "switch_on_plugin"
    assert refused["next_fields"] == {"plugin": "email_folder"}


def _assert_sender_named(refused) -> None:
    assert refused["code"] == "email_not_set_up"
    assert refused["text"] == NO_SENDER
    assert refused["next_action"] == "update_email_sender"
    assert "next_fields" not in refused


def _outbox(eng) -> list:
    with eng.connect() as conn:
        return list(conn.execute(select(m.outbox.c.id)).scalars())


def test_folder_off_names_the_folder_app(engine, monkeypatch):
    owner = door.person(engine)
    _customer(engine, owner, monkeypatch)
    number = _invoice(engine, owner, monkeypatch)
    _folder_off(engine)
    refused = _refuse(engine, owner, "email_invoice", {"invoice": number}, monkeypatch)
    _assert_folder_named(refused)
    assert "email_folder" in _switch_on_offer(engine, owner)
    assert _outbox(engine) == []


def test_smtp_on_without_sender_names_the_sender_card(engine, monkeypatch):
    owner = door.person(engine)
    _customer(engine, owner, monkeypatch)
    number = _invoice(engine, owner, monkeypatch)
    _smtp_on_without_sender(engine)
    refused = _refuse(engine, owner, "email_invoice", {"invoice": number}, monkeypatch)
    _assert_sender_named(refused)
    assert _tool(engine, owner, "update_email_sender") is not None
    assert _outbox(engine) == []


def test_both_mail_apps_off_names_the_smtp_app(engine, monkeypatch):
    owner = door.person(engine)
    _customer(engine, owner, monkeypatch)
    number = _invoice(engine, owner, monkeypatch)
    _smtp_on_without_sender(engine)
    with engine.begin() as conn:
        plugins.disable_plugin(conn, "email")
    assert _mail_apps(engine) == {"email": "disabled", "email_folder": "disabled"}
    refused = _refuse(engine, owner, "email_invoice", {"invoice": number}, monkeypatch)
    assert refused["code"] == "email_not_set_up"
    assert refused["text"] == NOT_SET_UP
    assert refused["next_action"] == "switch_on_plugin"
    assert refused["next_fields"] == {"plugin": "email"}
    assert {"email", "email_folder"} <= set(_switch_on_offer(engine, owner))


def test_no_mail_app_names_no_action(engine, monkeypatch):
    owner = door.person(engine)
    _customer(engine, owner, monkeypatch)
    number = _invoice(engine, owner, monkeypatch)
    _no_mail_app(engine)
    refused = _refuse(engine, owner, "email_invoice", {"invoice": number}, monkeypatch)
    assert refused["code"] == "email_not_set_up"
    assert refused["next_action"] is None
    assert "next_fields" not in refused
    assert refused["text"] == NO_MAIL_APP
    assert _outbox(engine) == []


@pytest.mark.parametrize("case", ["folder_off", "smtp_on_without_sender"])
def test_each_sales_sender_answers_the_same(engine, monkeypatch, case):
    owner = door.person(engine)
    _customer(engine, owner, monkeypatch)
    _play(engine, owner, "set_reminder_plan", {"steps": [3, 7, 14]}, monkeypatch, "2026-11-01")
    number = _invoice(engine, owner, monkeypatch)  # due 1 Dec 2026
    quote = _play(engine, owner, "create_estimate",
                  {"customer": CUSTOMER, "items": [{"item": "Copper Wire", "quantity": "2"}]},
                  monkeypatch)["data"]["number"]
    if case == "folder_off":
        _folder_off(engine)
        check = _assert_folder_named
    else:
        _smtp_on_without_sender(engine)
        check = _assert_sender_named
    check(_refuse(engine, owner, "email_estimate", {"estimate": quote}, monkeypatch))
    check(_refuse(engine, owner, "send_due_reminders", {"date": "2026-12-04"}, monkeypatch,
                  "2026-12-04"))
    check(_refuse(engine, owner, "send_payment_reminder", {"invoice": number}, monkeypatch,
                  "2026-12-04"))
    assert _outbox(engine) == []


def _raised(eng, preview, inp, day) -> Refusal:
    """The refusal the app itself raises, before the door turns it into an answer."""
    with eng.connect() as conn:
        with pytest.raises(Refusal) as raised:
            preview(company_ctx(conn, business_date=day), inp)
    return raised.value


@pytest.mark.parametrize("case", ["folder_off", "both_off"])
def test_the_raised_refusal_carries_the_app_to_switch_on(engine, monkeypatch, case):
    owner = door.person(engine)
    _customer(engine, owner, monkeypatch)
    _play(engine, owner, "set_reminder_plan", {"steps": [3, 7, 14]}, monkeypatch, "2026-11-01")
    number = _invoice(engine, owner, monkeypatch)  # due 1 Dec 2026
    quote = _play(engine, owner, "create_estimate",
                  {"customer": CUSTOMER, "items": [{"item": "Copper Wire", "quantity": "2"}]},
                  monkeypatch)["data"]["number"]
    if case == "folder_off":
        _folder_off(engine)
        app = "email_folder"
    else:
        _smtp_on_without_sender(engine)
        with engine.begin() as conn:
            plugins.disable_plugin(conn, "email")
        app = "email"
    late = date(2026, 12, 4)
    for preview, inp, day in (
            (send.preview_email, send.EmailInvoice(invoice=number), date(2026, 11, 15)),
            (send.preview_estimate, send.EmailEstimate(estimate=quote), date(2026, 11, 15)),
            (reminders.preview_send, reminders.SendDue(date=late), late),
            (reminders.preview_one, reminders.SendOne(invoice=number), late)):
        refused = _raised(engine, preview, inp, day)
        assert (refused.code, refused.message) == ("email_not_set_up", NOT_SET_UP)
        assert refused.data == {"next_action": "switch_on_plugin", "next_fields": {"plugin": app}}
    assert _outbox(engine) == []

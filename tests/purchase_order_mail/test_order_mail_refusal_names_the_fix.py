"""When mail is not set up, mailing a purchase order names the action that fixes it.

The refusal stays `email_not_set_up`: with the folder app recorded and off
it names that app to switch on; with the SMTP app `email` on and no sender
saved it names the sender card, which only the owner is offered.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import door, plugins
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_purchases import order_mail

TODAY = "2026-11-15"


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _stocked(eng, name) -> None:
    """The item as a stocked item, as the goods seeds keep it."""
    from erpclaw_core.common import company_ctx
    from erpclaw_core.masters import find_item, mark_stock_item

    with eng.begin() as conn:
        ctx = company_ctx(conn)
        item = find_item(ctx, name)
        if item["kind"] != "stock":
            mark_stock_item(ctx, item["id"])


def _mail_apps(eng) -> dict:
    with eng.connect() as conn:
        return dict(conn.execute(select(m.plugin_install.c.name, m.plugin_install.c.status).where(
            m.plugin_install.c.name.in_(("email", "email_folder")))).all())


def _order(eng, owner) -> str:
    _stocked(eng, "Copper Wire")
    _play(eng, owner, "add_supplier", {"name": "City Power", "email": "billing@citypower.example"})
    posted = _play(eng, owner, "create_purchase_order",
                   {"supplier": "City Power", "delivery_date": "2026-11-20",
                    "lines": [{"item": "Copper Wire", "quantity": "4"}]})
    return posted["data"]["number"]


@pytest.mark.parametrize("case", ["folder_off", "smtp_on_without_sender"])
def test_order_mail_names_the_fix(engine, monkeypatch, case):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    owner = door.person(engine)
    number = _order(engine, owner)
    with engine.begin() as conn:
        plugins.disable_plugin(conn, "email_folder")
    if case == "smtp_on_without_sender":
        plugins.install_plugin(engine, "email")
        assert _mail_apps(engine) == {"email": "installed", "email_folder": "disabled"}
    else:
        assert _mail_apps(engine) == {"email_folder": "disabled"}
    refused = door.act(engine, "email_purchase_order", {"order": number}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "email_not_set_up"
    if case == "folder_off":
        assert refused["text"] == "Email isn't set up."
        assert refused["next_action"] == "switch_on_plugin"
        assert refused["next_fields"] == {"plugin": "email_folder"}
    else:
        assert refused["text"] == ("Email isn't set up: the email sender is not saved. "
                                   "Only the owner can set up the email sender.")
        assert refused["next_action"] == "update_email_sender"
        assert "next_fields" not in refused
    with engine.connect() as conn:
        assert conn.execute(select(m.outbox.c.id)).first() is None


def test_order_mail_raised_refusal_carries_the_app_to_switch_on(engine, monkeypatch):
    """The refusal the app itself raises, before the door turns it into an answer."""
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    owner = door.person(engine)
    number = _order(engine, owner)
    with engine.begin() as conn:
        plugins.disable_plugin(conn, "email_folder")
    with engine.connect() as conn:
        with pytest.raises(Refusal) as raised:
            order_mail.preview_email_order(company_ctx(conn), order_mail.EmailPurchaseOrder(order=number))
    refused = raised.value
    assert (refused.code, refused.message) == ("email_not_set_up", "Email isn't set up.")
    assert refused.data == {"next_action": "switch_on_plugin", "next_fields": {"plugin": "email_folder"}}

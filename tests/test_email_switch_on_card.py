"""The switch-on card of the Email apps names every kind of mail they carry, not only the invoice."""
from __future__ import annotations

from erpclaw_core import plugins
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugin_switch import SwitchOnPlugin, preview_switch_on
from erpclaw_core.plugins import record_disabled, uninstall_plugin


def _card(engine, name: str) -> dict:
    with engine.begin() as conn:
        try:
            uninstall_plugin(conn, name)  # new books may hold it on; the card is for an app that is off
        except Refusal:
            pass
        record_disabled(conn, plugins.REGISTRY.plugins[name])
    with engine.connect() as conn:
        preview = preview_switch_on(company_ctx(conn), SwitchOnPlugin(plugin=name))
    return {label: value for label, value in (tuple(line) for line in preview.card.lines)}


def test_the_email_card_names_every_kind_of_mail_it_sends(engine):
    with engine.begin() as conn:
        uninstall_plugin(conn, "email_folder")  # only one mail app is on at a time
    card = _card(engine, "email")
    for kind in ("invoices", "quotes", "payment reminders", "repeating invoices", "purchase orders"):
        assert kind in card["Adds"], card
    assert card["What is sent"] == ("Each email you approve, to the address on file of the customer, or of the "
                                    "supplier for a purchase order.")


def test_the_folder_card_names_every_kind_of_mail_it_writes(engine):
    card = _card(engine, "email_folder")
    for kind in ("invoices", "quotes", "payment reminders", "repeating invoices", "purchase orders"):
        assert kind in card["Adds"], card
    assert card["Adds"].endswith("Nothing is sent.")

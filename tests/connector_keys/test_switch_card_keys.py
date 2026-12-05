"""The switch-on card names each connector host and each key, given or not, never a value."""
from __future__ import annotations

import json

import pytest

from erpclaw_core import connector_keys
from erpclaw_core.common import company_ctx
from erpclaw_core.plugin_switch import SwitchOnPlugin, preview_switch_on
from erpclaw_core.plugins import record_disabled, uninstall_plugin
from erpclaw_core.secrets import SecretValue

from keys_support import bank_feeds_connector, make_connector, payments_connector, plant

HOSTS = "api.stripe.com, api-m.paypal.com, api-m.sandbox.paypal.com"
GIVEN = "given by the ERPClaw app"
MISSING = "not given yet: add it in the ERPClaw app"

USA_CARD = [("Adds", ""),
            ("Connects to", "Nothing outside this computer."),
            ("What is sent", "Nothing."),
            ("From", "AvanSaber Inc 0.0.1"),
            ("Your books", "Nothing that is already there changes.")]
NO_KEYS_CARD = [("Adds", "Rates from the web."),
                ("Connects to", "rates.example.com"),
                ("What is sent", "Two currency codes."),
                ("From", "AvanSaber Inc 0.0.1"),
                ("Your books", "Nothing that is already there changes.")]


@pytest.fixture(autouse=True)
def _clean_keys():
    connector_keys.clear()
    yield
    connector_keys.clear()


@pytest.fixture
def connectors(engine, monkeypatch):
    """The demo books with the payments and bank feeds connectors and one connector without key names, each loaded
    and recorded switched off."""
    no_keys = make_connector("no_keys", "No keys", [], ["rates.example.com"], distribution="erpclaw-payments",
                             adds="Rates from the web.", sends="Two currency codes.")
    registry = plant(monkeypatch, payments_connector(), bank_feeds_connector(), no_keys)
    with engine.begin() as conn:
        uninstall_plugin(conn, "payments")  # new books install the real connector; the card needs it off
        uninstall_plugin(conn, "bank_feeds")
        for name in ("payments", "bank_feeds", "no_keys"):
            record_disabled(conn, registry.plugins[name])
    return engine


def _card_lines(engine, plugin: str) -> list:
    with engine.connect() as conn:
        preview = preview_switch_on(company_ctx(conn), SwitchOnPlugin(plugin=plugin))
    return [tuple(line) for line in preview.card.lines]


def _line(lines, label: str) -> str:
    return next(text for name, text in lines if name == label)


def test_payments_card_names_each_host_and_each_key_given(connectors):
    connector_keys.install({("payments", "stripe_restricted_key"): SecretValue("sk-first"),
                            ("payments", "paypal_client_id"): SecretValue("id-first"),
                            ("payments", "paypal_client_secret"): SecretValue("secret-first")})
    lines = _card_lines(connectors, "payments")
    assert _line(lines, "Connects to") == HOSTS
    assert _line(lines, "Keys") == (f"stripe restricted key ({GIVEN}), "
                                    f"paypal client id ({GIVEN}), "
                                    f"paypal client secret ({GIVEN})")
    labels = [name for name, _ in lines]
    assert labels.index("Keys") == labels.index("Connects to") + 1
    for value in ("sk-first", "id-first", "secret-first"):
        assert value not in json.dumps(lines)


def test_payments_card_marks_keys_the_app_has_not_given(connectors):
    connector_keys.install({("payments", "stripe_restricted_key"): SecretValue("sk-first")})
    lines = _card_lines(connectors, "payments")
    assert _line(lines, "Keys") == (f"stripe restricted key ({GIVEN}), "
                                    f"paypal client id ({MISSING}), "
                                    f"paypal client secret ({MISSING})")
    assert "sk-first" not in json.dumps(lines)


def test_bank_feeds_card_names_its_hosts_and_its_key(connectors):
    lines = _card_lines(connectors, "bank_feeds")
    assert _line(lines, "Connects to") == "bridge.simplefin.org, beta-bridge.simplefin.org"
    assert _line(lines, "Keys") == f"simplefin access url ({MISSING})"


def test_plugin_without_key_names_shows_todays_card_byte_for_byte(connectors):
    assert _card_lines(connectors, "usa") == USA_CARD
    assert _card_lines(connectors, "no_keys") == NO_KEYS_CARD
    connector_keys.install({("payments", "stripe_restricted_key"): SecretValue("sk-first")})
    assert _card_lines(connectors, "usa") == USA_CARD
    assert _card_lines(connectors, "no_keys") == NO_KEYS_CARD

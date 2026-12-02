"""One mail set-up check: the SMTP path and the folder path of the books."""
from __future__ import annotations

import pytest

from erpclaw_core import approvals, outbox, plugins
from erpclaw_core.common import Refusal, company_ctx

SENDER = {
    "from_address": "books@example.test",
    "display_name": "Company Books",
    "smtp_host": "smtp.example",
    "port": 587,
    "security": "starttls",
    "username": "books",
}


def _state(engine):
    with engine.connect() as conn:
        return outbox.mail_state(company_ctx(conn))


def _switch_to_smtp(engine):
    with engine.begin() as conn:
        plugins.disable_plugin(conn, "email_folder")
    plugins.install_plugin(engine, "email")


def _approve_sender(engine):
    contract = plugins.REGISTRY.contracts["update_email_sender"]
    card = approvals.propose(engine, contract, dict(SENDER))
    result = approvals.approve(engine, card.approval_id, card.digest)
    assert result.status == "committed"


def test_folder_connector_only(engine):
    assert _state(engine) == (False, None, True)


def test_no_connector(engine):
    with engine.begin() as conn:
        plugins.disable_plugin(conn, "email_folder")
    assert _state(engine) == (False, None, False)


def test_smtp_without_sender(engine):
    _switch_to_smtp(engine)
    assert _state(engine) == (True, None, False)


def test_smtp_with_sender(engine):
    _switch_to_smtp(engine)
    _approve_sender(engine)
    smtp_ok, sender, folder_ok = _state(engine)
    assert (smtp_ok, folder_ok) == (True, False)
    assert sender.from_address == SENDER["from_address"]
    assert sender.from_name == SENDER["display_name"]
    assert sender.reply_to is None


def test_other_refusal_passes_through(engine, monkeypatch):
    def broken(ctx):
        raise Refusal("the settings cannot be read", "settings_locked")

    monkeypatch.setattr(outbox, "sender", broken)
    with engine.connect() as conn:
        with pytest.raises(Refusal) as exc:
            outbox.mail_state(company_ctx(conn))
    assert exc.value.code == "settings_locked"

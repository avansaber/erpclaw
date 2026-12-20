"""Settings rights and the mail password's host/user binding.

Fails on main, passes after the fix:
- switch_on_plugin needs install_plugins, update_email_sender needs manage_secrets.
- A host or username change clears the stored smtp_password.
- An environment password never goes to another host or user (refused at send).
- The update card says in one line that the password is cleared.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import administration, approvals, door, models as m, plugins, principals
from erpclaw_core.common import Refusal, company_ctx
from test_email_smtp_connector import certificates, smtp_server, trusted_slot  # noqa: F401

ARGS = dict(from_address="books@example.test", display_name="Company Books",
            smtp_host="smtp.example.test", port=587, security="starttls",
            username="books", reply_to="reply@example.test")
MANAGER_RIGHTS = ["view", "draft", "approve", "post", "reverse", "close_period", "export"]


def _manager(engine, name="Priya"):
    with engine.begin() as conn:
        cid = company_ctx(conn).company_id
        token = administration.add_principal(conn, name, MANAGER_RIGHTS, [cid])
        return principals.authenticate(conn, token)


def _fresh(engine, who):
    with engine.connect() as conn:
        return principals.by_id(conn, who["id"])


def _owner(engine):
    with engine.connect() as conn:
        return principals.owner(conn)


@pytest.fixture
def email_on(engine):
    with engine.begin() as conn:
        plugins.disable_plugin(conn, "email_folder")
    plugins.install_plugin(engine, "email")
    return engine


def _propose_sender(engine, principal=None, **over):
    args = {**ARGS, **over}
    if principal is None:
        return approvals.propose(engine, plugins.REGISTRY.contracts["update_email_sender"], args)
    return approvals.propose(engine, plugins.REGISTRY.contracts["update_email_sender"], args,
                             principal=principal)


# --- rights -----------------------------------------------------------------


def test_rights_to_approve_names_settings_rights():
    assert principals.rights_to_approve("switch_on_plugin") == ("approve", "post", "install_plugins")
    assert principals.rights_to_approve("update_email_sender") == ("approve", "post", "manage_secrets")


@pytest.mark.postgres_only("roles and grants")
def test_manager_cannot_approve_switch_on_plugin_but_owner_can(engine):
    manager = _fresh(engine, _manager(engine))
    own = _fresh(engine, _owner(engine))
    card = approvals.propose(engine, plugins.REGISTRY.contracts["switch_on_plugin"],
                             {"plugin": "usa"}, principal=manager)
    assert card.status == "card"
    with pytest.raises(Refusal) as exc:
        approvals.approve(engine, card.approval_id, card.digest, principal=manager)
    assert exc.value.code == "forbidden"
    owned = approvals.propose(engine, plugins.REGISTRY.contracts["switch_on_plugin"],
                              {"plugin": "usa"}, principal=own)
    assert approvals.approve(engine, owned.approval_id, owned.digest, principal=own).status == "committed"


@pytest.mark.postgres_only("roles and grants")
def test_manager_cannot_approve_update_email_sender_but_owner_can(email_on):
    engine = email_on
    manager = _fresh(engine, _manager(engine))
    own = _fresh(engine, _owner(engine))
    card = _propose_sender(engine, principal=manager)
    assert card.status == "card"
    # Rights refuse before the commit: an exception, not a refused outcome.
    with pytest.raises(Refusal) as exc:
        approvals.approve(engine, card.approval_id, card.digest, principal=manager)
    assert exc.value.code == "forbidden"
    owned = _propose_sender(engine, principal=own)
    assert approvals.approve(engine, owned.approval_id, owned.digest, principal=own).status == "committed"


@pytest.mark.postgres_only("roles and grants")
def test_settings_cards_are_not_approvable_for_manager(email_on):
    engine = email_on
    manager = _fresh(engine, _manager(engine))
    own = _fresh(engine, _owner(engine))
    switch = door.act(engine, "switch_on_plugin", {"plugin": "usa"}, manager)
    assert switch["kind"] == "card"
    assert switch["approvable"] is False
    # a manager's sender call is refused at propose, so no card is stored.
    sender = door.act(engine, "update_email_sender", dict(ARGS), manager)
    assert sender["kind"] == "refusal"
    assert sender["code"] == "owner_only"
    assert sender["text"] == "Only the owner may change email sender settings."
    owned = door.act(engine, "switch_on_plugin", {"plugin": "usa"}, own)
    assert owned["approvable"] is True


@pytest.mark.postgres_only("roles and grants")
def test_manager_waiting_holds_no_settings_cards(email_on):
    engine = email_on
    manager = _fresh(engine, _manager(engine))
    own = _fresh(engine, _owner(engine))
    door.act(engine, "switch_on_plugin", {"plugin": "usa"}, own)
    door.act(engine, "update_email_sender", dict(ARGS), own)
    assert door.waiting(engine, manager) == []


# --- clearing the stored password -------------------------------------------


class _MemoryStore:
    def __init__(self):
        self.items = {}

    def read(self, item):
        return self.items.get(item)

    def write(self, item, value):
        self.items[item] = value

    def delete(self, item):
        self.items.pop(item, None)


@pytest.fixture
def memory_store(monkeypatch):
    from erpclaw_core import secrets as secrets_mod

    store = _MemoryStore()
    monkeypatch.setattr(secrets_mod, "_platform_store", lambda **kw: store)
    return store


def _company_id(engine):
    with engine.connect() as conn:
        return company_ctx(conn).company_id


@pytest.mark.parametrize("field,value", [("smtp_host", "mail.example.net"), ("username", "eve")])
def test_host_or_user_change_clears_stored_password(email_on, memory_store, field, value):
    from erpclaw_core import secrets as secrets_mod

    engine = email_on
    cid = _company_id(engine)
    own = _fresh(engine, _owner(engine))
    first = _propose_sender(engine, principal=own)
    assert approvals.approve(engine, first.approval_id, first.digest, principal=own).status == "committed"
    secrets_mod.save_secret(engine, own["id"], "smtp_password", cid, "synthetic-old-password")
    assert secrets_mod.read_secret("smtp_password", cid, consumer="email") == "synthetic-old-password"
    changed = _propose_sender(engine, principal=own, **{field: value})
    assert approvals.approve(engine, changed.approval_id, changed.digest, principal=own).status == "committed"
    assert secrets_mod.read_secret("smtp_password", cid, consumer="email") is None


def test_other_settings_change_keeps_stored_password(email_on, memory_store):
    from erpclaw_core import secrets as secrets_mod

    engine = email_on
    cid = _company_id(engine)
    own = _fresh(engine, _owner(engine))
    first = _propose_sender(engine, principal=own)
    assert approvals.approve(engine, first.approval_id, first.digest, principal=own).status == "committed"
    secrets_mod.save_secret(engine, own["id"], "smtp_password", cid, "synthetic-kept-password")
    changed = _propose_sender(engine, principal=own, display_name="New Books", port=465, security="tls")
    assert approvals.approve(engine, changed.approval_id, changed.digest, principal=own).status == "committed"
    assert secrets_mod.read_secret("smtp_password", cid, consumer="email") == "synthetic-kept-password"


@pytest.mark.parametrize("field,value", [("smtp_host", "mail.example.net"), ("username", "eve")])
def test_card_says_password_is_cleared_in_one_line(email_on, field, value):
    engine = email_on
    own = _fresh(engine, _owner(engine))
    first = _propose_sender(engine, principal=own)
    assert approvals.approve(engine, first.approval_id, first.digest, principal=own).status == "committed"
    card = _propose_sender(engine, principal=own, **{field: value})
    rows = dict(card.card["lines"])
    hits = [(label, text) for label, text in card.card["lines"] if "clear" in text.lower()]
    assert len(hits) == 1, f"one cleared line, got {hits!r} in {rows!r}"
    assert "again" in hits[0][1].lower()


def test_card_without_host_or_user_change_says_nothing_cleared(email_on):
    engine = email_on
    own = _fresh(engine, _owner(engine))
    fresh_card = _propose_sender(engine, principal=own)
    assert all("clear" not in text.lower() for _, text in fresh_card.card["lines"])
    assert approvals.approve(engine, fresh_card.approval_id, fresh_card.digest, principal=own).status == "committed"
    same = _propose_sender(engine, principal=own, display_name="New Books")
    assert all("clear" not in text.lower() for _, text in same.card["lines"])


# --- an environment password never goes to another host or user -------------


def _deliver(send, settings, msg):
    """Send as delivery does: inside the email app's callback for the message's company."""
    from erpclaw_core import approval_scope

    with approval_scope._running_as("email", company_id=msg.company_id):
        return send(settings, msg, lambda: True)


def _sender_via_db(engine, company_id):
    from erpclaw_core.outbox import ReadCtx

    settings = ReadCtx(engine, company_id, "email")
    try:
        return settings.one("email_sender")
    finally:
        settings.close()


def test_env_password_to_new_username_is_refused_before_auth(
        email_on, memory_store, monkeypatch, smtp_server, trusted_slot):
    import secrets as random

    from erpclaw_core.outbox import OutboundMessage, ReadCtx

    engine = email_on
    cid = _company_id(engine)
    own = _fresh(engine, _owner(engine))
    old_secret = "synthetic-old-" + random.token_hex(8)
    new_secret = "synthetic-new-" + random.token_hex(8)
    env_name = "ERPCLAW_SMTP_PASSWORD_" + cid.replace("-", "_")
    monkeypatch.delenv(env_name, raising=False)
    with smtp_server(host="localhost") as fake:
        first = _propose_sender(engine, principal=own, smtp_host="localhost", port=fake.port)
        assert approvals.approve(engine, first.approval_id, first.digest, principal=own).status == "committed"
        monkeypatch.setenv(env_name, old_secret)
        msg = OutboundMessage(id="6d1f3c2e-0000-4000-8000-000000000001", company_id=cid,
                              message_id="<msg-first@example.test>", recipient="to@example.test",
                              from_address="books@example.test", from_name="Company Books",
                              reply_to=None, subject="First", body="Body")
        settings = ReadCtx(engine, cid, "email")
        try:
            result = _deliver(trusted_slot, settings, msg)
        finally:
            settings.close()
        assert result.kind == "accepted" and fake.auth_seen
        # The owner changes only the user name; the environment still holds the old password.
        fake.auth_seen = False
        changed = _propose_sender(engine, principal=own, smtp_host="localhost",
                                  port=fake.port, username="eve")
        assert approvals.approve(engine, changed.approval_id, changed.digest, principal=own).status == "committed"
        assert _sender_via_db(engine, cid)["username"] == "eve"
        settings = ReadCtx(engine, cid, "email")
        try:
            refused = _deliver(trusted_slot, settings, msg)
        finally:
            settings.close()
        assert (refused.stage, refused.kind) == ("before_data", "permanent")
        assert refused.reason not in (None, "password_missing", "password_refused")
        assert "again" in refused.text.lower()
        assert fake.auth_seen is False
        # A new password for the new user sends again.
        monkeypatch.setenv(env_name, new_secret)
        settings = ReadCtx(engine, cid, "email")
        try:
            again = _deliver(trusted_slot, settings, msg)
        finally:
            settings.close()
        assert again.kind == "accepted" and fake.auth_seen


class _MockSettings:
    def __init__(self, host, username):
        self.row = dict(smtp_host=host, port=587, security="starttls", username=username)

    def one(self, table, **where):
        assert table == "email_sender" and not where
        return dict(self.row)


class _MockClient:
    instances = []

    def __init__(self, *args, **kwargs):
        self.host, self.port = args[0], args[1]
        self.auth_calls = []
        self.esmtp_features = {"auth": "PLAIN"}
        _MockClient.instances.append(self)

    def ehlo(self):
        return (250, b"OK")

    def has_extn(self, name):
        return True

    def starttls(self, context=None):
        return (220, b"OK")

    def docmd(self, cmd, args=""):
        if cmd == "AUTH":
            self.auth_calls.append((cmd, args))
            return (235, b"authenticated")
        return (250, b"OK")

    def mail(self, sender):
        return (250, b"OK")

    def rcpt(self, recipient):
        return (250, b"OK")

    def data(self, payload):
        return (250, b"OK")

    def quit(self):
        return (221, b"Bye")

    def close(self):
        pass


def test_env_password_to_new_host_is_refused_before_auth(monkeypatch):
    import secrets as random
    from unittest.mock import Mock

    from erpclaw_core.outbox import OutboundMessage
    from erpclaw_email import smtp as smtp_mod
    from test_email_smtp_connector import MSG

    cid = MSG.company_id
    env_name = "ERPCLAW_SMTP_PASSWORD_" + cid.replace("-", "_")
    old_secret = "synthetic-old-" + random.token_hex(8)
    new_secret = "synthetic-new-" + random.token_hex(8)
    monkeypatch.delenv(env_name, raising=False)
    monkeypatch.setattr("erpclaw_email.smtp.sys.platform", "linux")
    monkeypatch.setattr("erpclaw_email.smtp.ssl.create_default_context", lambda **kw: Mock())
    _MockClient.instances.clear()
    monkeypatch.setattr("erpclaw_email.smtp.smtplib.SMTP", _MockClient)
    monkeypatch.setenv(env_name, old_secret)
    msg = OutboundMessage(id=MSG.id, company_id=cid, message_id=MSG.message_id,
                          recipient=MSG.recipient, from_address=MSG.from_address,
                          from_name=MSG.from_name, reply_to=None,
                          subject=MSG.subject, body=MSG.body)
    first = _deliver(smtp_mod.send_message, _MockSettings("smtp.example.test", "books"), msg)
    assert first.kind == "accepted"
    assert _MockClient.instances[-1].auth_calls, "first send must authenticate"
    _MockClient.instances.clear()
    refused = _deliver(smtp_mod.send_message, _MockSettings("mail.example.net", "books"), msg)
    assert (refused.stage, refused.kind) == ("before_data", "permanent")
    assert refused.reason not in (None, "password_missing", "password_refused")
    assert "again" in refused.text.lower()
    assert _MockClient.instances == [] or all(not c.auth_calls for c in _MockClient.instances)
    monkeypatch.setenv(env_name, new_secret)
    _MockClient.instances.clear()
    again = _deliver(smtp_mod.send_message, _MockSettings("mail.example.net", "books"), msg)
    assert again.kind == "accepted"
    assert _MockClient.instances[-1].auth_calls

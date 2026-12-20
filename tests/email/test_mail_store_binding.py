"""The mail password's HMAC key and host/user binding live in the system secret store.

Fails on main, passes after the fix:
- With a usable store (the memory store the email tests use), a save and a send
  keep the key and the binding in the store, never in files under data_root.
- A server started with another data_root keeps the binding: the password bound
  to one host is still refused for another, instead of binding fresh.
- A key or binding found in the old files is moved into the store once and the
  files are deleted. With none anywhere, first use binds as today.
- Every failure to read or write the store fails closed: no send, a clear refusal.
- Where this OS has no store, the files hold the binding, as before.
"""
from __future__ import annotations

import json
import secrets as random
from unittest.mock import Mock

import pytest

from erpclaw_core import approval_scope, approvals, plugins
from erpclaw_core.common import company_ctx
from erpclaw_core.db import data_root
from erpclaw_core.outbox import OutboundMessage, ReadCtx
from erpclaw_email import smtp

ARGS = dict(from_address="books@example.test", display_name="Company Books",
            smtp_host="smtp.example.test", port=587, security="starttls",
            username="books", reply_to="reply@example.test")
SAVE_AGAIN = "save_sender_settings_again"
KEY_ITEM = "erpclaw-v3-smtp-binding-key"


def _binding_item(cid: str) -> str:
    return "erpclaw-v3-smtp-binding-" + cid


class _Client:
    """Smtplib.SMTP's interface as the connector uses it; records every AUTH."""

    def __init__(self, host, port, **kwargs):
        self.host, self.port = host, port
        self.auth_calls = []
        self.esmtp_features = {"auth": "PLAIN"}

    def ehlo(self):
        return (250, b"OK")

    def has_extn(self, name):
        return True

    def starttls(self, context=None):
        return (220, b"OK")

    def docmd(self, cmd, args=""):
        if cmd == "AUTH":
            self.auth_calls.append(args)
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


@pytest.fixture
def wire(monkeypatch):
    """Every client the connector opens, with no network and no TLS."""
    clients = []

    def connect(*args, **kwargs):
        clients.append(_Client(*args, **kwargs))
        return clients[-1]

    monkeypatch.setattr("erpclaw_email.smtp.ssl.create_default_context", lambda **kw: Mock())
    monkeypatch.setattr("erpclaw_email.smtp.smtplib.SMTP", connect)
    return clients


def _authenticated(clients) -> bool:
    return any(client.auth_calls for client in clients)


@pytest.fixture
def email_on(engine):
    with engine.begin() as conn:
        plugins.disable_plugin(conn, "email_folder")
    plugins.install_plugin(engine, "email")
    return engine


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


def _cid(engine) -> str:
    with engine.connect() as conn:
        return company_ctx(conn).company_id


def _env(cid: str) -> str:
    return "ERPCLAW_SMTP_PASSWORD_" + cid.replace("-", "_")


def _save(engine, **over):
    card = approvals.propose(engine, plugins.REGISTRY.contracts["update_email_sender"], {**ARGS, **over})
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out
    return out


def _deliver(settings, msg):
    """Send as delivery does: inside the email app's callback for the message's company."""
    with approval_scope._running_as("email", company_id=msg.company_id):
        return smtp.send_message(settings, msg, lambda: True)


def _send(engine, cid):
    msg = OutboundMessage(id="6d1f3c2e-0000-4000-8000-000000000134", company_id=cid,
                          message_id="<msg@example.test>", recipient="to@example.test",
                          from_address="books@example.test", from_name="Company Books",
                          reply_to=None, subject="Subject", body="Body")
    settings = ReadCtx(engine, cid, "email")
    try:
        return _deliver(settings, msg)
    finally:
        settings.close()


class _Settings:
    def __init__(self, host="smtp.example.test", username="books"):
        self.row = dict(smtp_host=host, port=587, security="starttls", username=username)

    def one(self, table, **where):
        return dict(self.row)


def _message(cid):
    return OutboundMessage(id="6d1f3c2e-0000-4000-8000-000000000135", company_id=cid,
                           message_id="<msg-first@example.test>", recipient="to@example.test",
                           from_address="books@example.test", from_name=None, reply_to=None,
                           subject="Subject", body="Body")


def _password(prefix="synthetic-") -> str:
    return prefix + random.token_hex(8)


def _key_file():
    return data_root() / "smtp_password_binding.key"


def _binding_file(cid):
    return data_root() / "smtp_password_binding" / (cid + ".json")


def _assert_save_again(out, clients):
    assert (out.stage, out.kind, out.reason) == ("before_data", "permanent", SAVE_AGAIN)
    assert "Save the email sender settings again" in out.text
    assert not _authenticated(clients), "no AUTH may follow a refused binding"


def _assert_binding_refused(out, clients):
    assert (out.stage, out.kind, out.reason) == ("before_data", "permanent", smtp.BINDING_REASON)
    assert not _authenticated(clients), "the password never reaches the other host"


# --- the key and the binding are in the store, not in files -------------------------------


def test_key_and_binding_live_in_the_store_not_in_files(email_on, wire, memory_store, monkeypatch):
    engine = email_on
    cid, secret = _cid(engine), _password()
    monkeypatch.setenv(_env(cid), secret)
    _save(engine)
    assert _send(engine, cid).kind == "accepted"
    key = memory_store.items.get(KEY_ITEM)
    assert isinstance(key, str) and len(key) == 64
    assert all(c in "0123456789abcdef" for c in key)
    binding = json.loads(memory_store.items[_binding_item(cid)])
    assert (binding["smtp_host"], binding["username"]) == ("smtp.example.test", "books")
    assert binding["password_hmac"] == smtp._password_hmac(bytes.fromhex(key), cid, secret)
    assert "password_sha256" not in memory_store.items[_binding_item(cid)]
    assert list(data_root().glob("smtp_password_binding*")) == []
    assert not _key_file().exists() and not _binding_file(cid).exists()


def test_first_use_with_an_empty_store_binds_as_today(wire, memory_store, monkeypatch):
    cid = "c0ffee00-0000-4000-8000-000000000134"
    monkeypatch.setenv(_env(cid), _password())
    assert _deliver(_Settings(), _message(cid)).kind == "accepted"
    assert KEY_ITEM in memory_store.items and _binding_item(cid) in memory_store.items
    assert list(data_root().glob("smtp_password_binding*")) == []


# --- another data folder keeps the binding -------------------------------------------------


def test_another_data_root_keeps_the_binding(email_on, wire, memory_store, monkeypatch, tmp_path):
    engine = email_on
    cid = _cid(engine)
    monkeypatch.setenv(_env(cid), _password("synthetic-old-"))
    _save(engine)
    assert _send(engine, cid).kind == "accepted"
    _save(engine, smtp_host="mail.example.net")
    wire.clear()
    _assert_binding_refused(_send(engine, cid), wire)
    # A server started from another folder keeps the binding: the password bound
    # to the old host is still refused for the new one, not bound fresh.
    monkeypatch.setenv("ERPCLAW_HOME", str(tmp_path / "other-home"))
    wire.clear()
    _assert_binding_refused(_send(engine, cid), wire)
    monkeypatch.setenv(_env(cid), _password("synthetic-new-"))
    wire.clear()
    assert _send(engine, cid).kind == "accepted" and _authenticated(wire)


def test_a_new_host_still_clears_the_stored_password(email_on, wire, memory_store, monkeypatch, tmp_path):
    from erpclaw_core import principals, secrets as secrets_mod

    engine = email_on
    cid = _cid(engine)
    monkeypatch.delenv(_env(cid), raising=False)
    with engine.connect() as conn:
        owner = principals.owner(conn)
    secret = _password()
    _save(engine)
    secrets_mod.save_secret(engine, owner["id"], "smtp_password", cid, secret)
    assert _send(engine, cid).kind == "accepted"
    monkeypatch.setenv("ERPCLAW_HOME", str(tmp_path / "other-home"))
    _save(engine, smtp_host="mail.example.net")
    assert secrets_mod.read_secret("smtp_password", cid, consumer="email") is None
    secrets_mod.save_secret(engine, owner["id"], "smtp_password", cid, secret)
    wire.clear()
    out = _send(engine, cid)
    assert out.kind == "accepted" and wire[-1].host == "mail.example.net"


# --- the old files are moved once and deleted ----------------------------------------------


def test_old_files_are_moved_once_and_deleted(email_on, wire, monkeypatch):
    from erpclaw_core import secrets as secrets_mod

    engine = email_on
    cid = _cid(engine)
    monkeypatch.setenv(_env(cid), _password("synthetic-old-"))
    _save(engine)
    assert _send(engine, cid).kind == "accepted"
    old_key, old_binding = _key_file().read_text(encoding="ascii"), _binding_file(cid).read_bytes()
    store = _MemoryStore()
    monkeypatch.setattr(secrets_mod, "_platform_store", lambda **kw: store)
    assert _send(engine, cid).kind == "accepted"
    assert store.items[KEY_ITEM] == old_key
    assert store.items[_binding_item(cid)] == old_binding.decode("utf-8")
    assert not _key_file().exists() and not _binding_file(cid).exists()
    # Moved once: a second send uses the store and writes nothing back to files.
    assert _send(engine, cid).kind == "accepted"
    assert store.items[KEY_ITEM] == old_key
    assert store.items[_binding_item(cid)] == old_binding.decode("utf-8")
    assert list(data_root().glob("smtp_password_binding*")) == []
    # The moved binding still binds: after a host change the old password is refused.
    _save(engine, smtp_host="mail.example.net")
    wire.clear()
    _assert_binding_refused(_send(engine, cid), wire)


# --- every store failure fails closed --------------------------------------------------------


def test_a_store_that_cannot_be_read_refuses_the_send(email_on, wire, memory_store, monkeypatch):
    engine = email_on
    cid = _cid(engine)
    monkeypatch.setenv(_env(cid), _password())
    _save(engine)
    assert _send(engine, cid).kind == "accepted"
    real_read = memory_store.read
    monkeypatch.setattr(memory_store, "read", Mock(side_effect=RuntimeError("synthetic store failure")))
    wire.clear()
    _assert_save_again(_send(engine, cid), wire)
    monkeypatch.setattr(memory_store, "read", real_read)
    wire.clear()
    assert _send(engine, cid).kind == "accepted" and _authenticated(wire)


def test_a_store_that_cannot_be_written_refuses_first_use(wire, memory_store, monkeypatch):
    cid = "c0ffee00-0000-4000-8000-000000000135"
    monkeypatch.setenv(_env(cid), _password())
    monkeypatch.setattr(memory_store, "write", Mock(side_effect=RuntimeError("synthetic store failure")))
    _assert_save_again(_deliver(_Settings(), _message(cid)), wire)


# --- where this OS has no store, the files hold the binding ----------------------------------


def test_without_a_store_the_files_hold_the_binding_as_before(email_on, wire, monkeypatch):
    from erpclaw_core import secrets as secrets_mod

    monkeypatch.setattr(secrets_mod, "_platform_store", lambda **kw: secrets_mod._UnavailableStore())
    engine = email_on
    cid = _cid(engine)
    monkeypatch.setenv(_env(cid), _password())
    _save(engine)
    assert _send(engine, cid).kind == "accepted"
    assert _key_file().exists() and _binding_file(cid).exists()

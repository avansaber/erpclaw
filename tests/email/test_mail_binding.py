"""The mail password's host and user binding fails closed and keeps a keyed hash.

- A binding that is missing, cannot be read or cannot be written gives no send:
  a permanent refusal before AUTH whose code names the step (save the sender
  settings again). A save writes the binding again, and the send goes.
- The binding file holds an HMAC-SHA256 of the password under a server key that
  lives in its own owner-only file, never a plain hash; another key gives
  another value. Neither the key nor the password is logged or stored in the books.
- Still holds: a password never goes to another host or user, and saving
  the settings again does not move it there.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets as random
import stat
from unittest.mock import Mock

import pytest
from sqlalchemy import select

from erpclaw_core import approval_scope, approvals, models as m, plugins
from erpclaw_core.common import company_ctx
from erpclaw_core.db import data_root
from erpclaw_core.outbox import OutboundMessage, ReadCtx
from erpclaw_email import smtp

ARGS = dict(from_address="books@example.test", display_name="Company Books",
            smtp_host="smtp.example.test", port=587, security="starttls",
            username="books", reply_to="reply@example.test")
SAVE_AGAIN = "save_sender_settings_again"
ROOT = hasattr(os, "geteuid") and os.geteuid() == 0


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
    msg = OutboundMessage(id="6d1f3c2e-0000-4000-8000-000000000118", company_id=cid,
                          message_id="<msg@example.test>", recipient="to@example.test",
                          from_address="books@example.test", from_name="Company Books",
                          reply_to=None, subject="Subject", body="Body")
    settings = ReadCtx(engine, cid, "email")
    try:
        return _deliver(settings, msg)
    finally:
        settings.close()


def _binding_file(cid):
    return data_root() / "smtp_password_binding" / (cid + ".json")


def _key_file():
    return data_root() / "smtp_password_binding.key"


def _assert_save_again(out, clients):
    assert (out.stage, out.kind, out.reason) == ("before_data", "permanent", SAVE_AGAIN)
    assert "Save the email sender settings again" in out.text
    assert not _authenticated(clients), "no AUTH may follow a refused binding"


def _password(prefix="synthetic-") -> str:
    return prefix + random.token_hex(8)


# --- a keyed hash ------------------------------------------------------------------------


def test_the_saved_binding_holds_an_hmac_under_the_server_key(email_on, wire, monkeypatch):
    engine = email_on
    cid, secret = _cid(engine), _password()
    monkeypatch.setenv(_env(cid), secret)
    _save(engine)
    raw = _binding_file(cid).read_text(encoding="utf-8")
    data = json.loads(raw)
    key = bytes.fromhex(_key_file().read_text(encoding="ascii"))
    assert len(key) == 32
    expected = hmac.new(key, b"\0".join((b"erpclaw smtp password", cid.encode(), secret.encode())),
                        hashlib.sha256).hexdigest()
    assert data["password_hmac"] == expected
    assert (data["smtp_host"], data["username"]) == ("smtp.example.test", "books")
    assert "password_sha256" not in data
    for plain in (secret, hashlib.sha256(secret.encode()).hexdigest(),
                  hashlib.sha256((cid + secret).encode()).hexdigest(), key.hex()):
        assert plain not in raw
    out = _send(engine, cid)
    assert out.kind == "accepted" and _authenticated(wire)


def test_another_key_gives_another_value(email_on, monkeypatch, tmp_path):
    engine = email_on
    cid, secret = _cid(engine), _password()
    monkeypatch.setenv(_env(cid), secret)
    values, keys = [], []
    for home in ("first", "second"):
        monkeypatch.setenv("ERPCLAW_HOME", str(tmp_path / home))
        _save(engine, display_name=f"Books {home}")
        values.append(json.loads(_binding_file(cid).read_text(encoding="utf-8"))["password_hmac"])
        keys.append(bytes.fromhex(_key_file().read_text(encoding="ascii")))
    assert keys[0] != keys[1]
    assert values[0] != values[1]
    # The value depends on the key, the company and the password, and on nothing else.
    one, two = random.token_bytes(32), random.token_bytes(32)
    assert smtp._password_hmac(one, cid, secret) == smtp._password_hmac(one, cid, secret)
    assert smtp._password_hmac(one, cid, secret) != smtp._password_hmac(two, cid, secret)
    assert smtp._password_hmac(one, cid, secret) != hashlib.sha256(secret.encode()).hexdigest()


@pytest.mark.skipif(os.name != "posix", reason="owner-only modes are POSIX permission bits")
def test_the_key_and_the_binding_are_owner_only_files_apart(email_on, monkeypatch):
    engine = email_on
    cid = _cid(engine)
    monkeypatch.setenv(_env(cid), _password())
    _save(engine)
    key, binding = _key_file(), _binding_file(cid)
    assert stat.S_IMODE(key.stat().st_mode) == 0o600
    assert stat.S_IMODE(binding.stat().st_mode) == 0o600
    assert stat.S_IMODE(binding.parent.stat().st_mode) == 0o700
    assert key.parent == data_root() and key.parent != binding.parent
    assert key.read_text(encoding="ascii") not in binding.read_text(encoding="utf-8")


def test_neither_the_key_nor_the_password_is_logged_or_kept_in_the_books(
        email_on, wire, monkeypatch, caplog, capsys):
    engine = email_on
    caplog.set_level(logging.DEBUG)
    cid, secret = _cid(engine), _password()
    monkeypatch.setenv(_env(cid), secret)
    outcomes = [_save(engine)]
    outcomes.append(_send(engine, cid))
    _binding_file(cid).unlink()
    outcomes.append(_send(engine, cid))
    outcomes.append(_save(engine, display_name="Books again"))
    outcomes.append(_send(engine, cid))
    key = _key_file().read_text(encoding="ascii")
    with engine.connect() as conn:
        books = [conn.execute(select(table)).mappings().all()
                 for table in (m.approval, m.operation_outcome, m.audit_log)]
    captured = capsys.readouterr()
    seen = repr(outcomes) + repr(books) + caplog.text + captured.out + captured.err
    for value in (secret, key, hashlib.sha256(secret.encode()).hexdigest()):
        assert value not in seen


# --- fail closed: missing ----------------------------------------------------------------


@pytest.mark.parametrize("lost", ["binding", "binding_folder", "key"])
def test_a_missing_binding_gives_no_send_until_the_settings_are_saved_again(
        email_on, wire, monkeypatch, lost):
    engine = email_on
    cid = _cid(engine)
    monkeypatch.setenv(_env(cid), _password())
    _save(engine)
    assert _send(engine, cid).kind == "accepted"
    if lost == "binding":
        _binding_file(cid).unlink()
    elif lost == "binding_folder":
        _binding_file(cid).unlink()
        _binding_file(cid).parent.rmdir()
    else:
        _key_file().unlink()
    wire.clear()
    _assert_save_again(_send(engine, cid), wire)
    _save(engine, display_name="Books again")
    wire.clear()
    out = _send(engine, cid)
    assert out.kind == "accepted" and _authenticated(wire)


# --- fail closed: unreadable -------------------------------------------------------------


@pytest.mark.parametrize("damage", ["not_json", "plain_hash", "another_key", "bad_key",
                                    "binding_not_readable", "key_not_readable"])
def test_an_unreadable_binding_gives_no_send(email_on, wire, monkeypatch, damage):
    engine = email_on
    cid, secret = _cid(engine), _password()
    monkeypatch.setenv(_env(cid), secret)
    _save(engine)
    assert _send(engine, cid).kind == "accepted"
    binding, key = _binding_file(cid), _key_file()
    if damage in ("binding_not_readable", "key_not_readable") and ROOT:
        pytest.skip("root reads a file whatever its mode")
    if damage == "not_json":
        binding.write_bytes(b"\xff\xfe not a binding")
    elif damage == "plain_hash":
        binding.write_text(json.dumps({"smtp_host": ARGS["smtp_host"], "username": ARGS["username"],
                                       "password_sha256": hashlib.sha256(secret.encode()).hexdigest()}),
                           encoding="utf-8")
    elif damage == "another_key":
        key.write_text(random.token_bytes(32).hex(), encoding="ascii")
    elif damage == "bad_key":
        key.write_text("not a key", encoding="ascii")
    elif damage == "binding_not_readable":
        os.chmod(binding, 0)
    else:
        os.chmod(key, 0)
    wire.clear()
    try:
        _assert_save_again(_send(engine, cid), wire)
        if damage.endswith("not_readable"):
            os.chmod(binding if damage.startswith("binding") else key, 0o600)
        _save(engine, display_name="Books again")
        wire.clear()
        assert _send(engine, cid).kind == "accepted" and _authenticated(wire)
    finally:
        for path in (binding, key):
            if path.exists():
                os.chmod(path, 0o600)


# --- fail closed: cannot be written ------------------------------------------------------


class _ReplaceFails:
    """The smtp module's os, whose replace (the binding's atomic write) fails."""

    def __getattr__(self, name):
        return getattr(os, name)

    @staticmethod
    def replace(*args, **kwargs):
        raise PermissionError("read-only data folder")


@pytest.mark.parametrize("how", ["replace_fails", "read_only_folder"])
@pytest.mark.parametrize("saved_with_password", [True, False])
def test_a_binding_that_cannot_be_written_gives_no_send(
        email_on, wire, monkeypatch, how, saved_with_password):
    """A new password (or the first one after a save with none) must be bound before AUTH.
    When the binding cannot be written, nothing is sent and the old binding stands."""
    if how == "read_only_folder" and ROOT:
        pytest.skip("root writes whatever the mode")
    engine = email_on
    cid, first, second = _cid(engine), _password("synthetic-first-"), _password("synthetic-second-")
    if saved_with_password:
        monkeypatch.setenv(_env(cid), first)
    else:
        monkeypatch.delenv(_env(cid), raising=False)
    _save(engine)
    before = _binding_file(cid).read_bytes()
    monkeypatch.setenv(_env(cid), second)
    folder = _binding_file(cid).parent
    if how == "replace_fails":
        monkeypatch.setattr(smtp, "os", _ReplaceFails())
    else:
        os.chmod(folder, 0o500)
    wire.clear()
    try:
        _assert_save_again(_send(engine, cid), wire)
    finally:
        os.chmod(folder, 0o700)
        monkeypatch.setattr(smtp, "os", os)
    assert _binding_file(cid).read_bytes() == before
    if saved_with_password:
        monkeypatch.setenv(_env(cid), first)  # the bound password still goes to its own host
        wire.clear()
        assert _send(engine, cid).kind == "accepted" and _authenticated(wire)


@pytest.mark.parametrize("home", ["under_a_file", "read_only_folder"])
def test_a_first_send_where_nothing_can_be_written_gives_no_send(wire, monkeypatch, tmp_path, home):
    """No key and no binding, and none can be written: no first binding, no send."""
    if home == "under_a_file":
        blocker = tmp_path / "a-file"
        blocker.write_text("not a folder", encoding="utf-8")
        monkeypatch.setenv("ERPCLAW_HOME", str(blocker / "home"))
    else:
        if ROOT:
            pytest.skip("root writes whatever the mode")
        folder = tmp_path / "read-only-home"
        folder.mkdir(mode=0o500)
        monkeypatch.setenv("ERPCLAW_HOME", str(folder))
    cid = "c0ffee00-0000-4000-8000-000000000118"
    monkeypatch.setenv(_env(cid), _password())

    class Settings:
        def one(self, table, **where):
            return dict(smtp_host="smtp.example.test", port=587, security="starttls", username="books")

    msg = OutboundMessage(id="6d1f3c2e-0000-4000-8000-000000000119", company_id=cid,
                          message_id="<msg-first@example.test>", recipient="to@example.test",
                          from_address="books@example.test", from_name=None, reply_to=None,
                          subject="Subject", body="Body")
    _assert_save_again(_deliver(Settings(), msg), wire)


def test_a_save_that_cannot_write_the_binding_says_so_and_the_send_refuses(
        email_on, wire, monkeypatch):
    engine = email_on
    cid = _cid(engine)
    monkeypatch.setenv(_env(cid), _password("synthetic-first-"))
    _save(engine)
    monkeypatch.setenv(_env(cid), _password("synthetic-second-"))
    monkeypatch.setattr(smtp, "os", _ReplaceFails())
    out = _save(engine, display_name="Books again")
    monkeypatch.setattr(smtp, "os", os)
    assert "could not be written" in out.text
    # The stale binding is gone, so the send refuses rather than trust it.
    assert not _binding_file(cid).exists()
    wire.clear()
    _assert_save_again(_send(engine, cid), wire)
    _save(engine, display_name="Books third")
    wire.clear()
    assert _send(engine, cid).kind == "accepted" and _authenticated(wire)


# --- Still holds, with the binding written at the save ------------------------------------


def test_a_host_change_keeps_the_environment_password_off_the_new_host(email_on, wire, monkeypatch):
    engine = email_on
    cid = _cid(engine)
    monkeypatch.setenv(_env(cid), _password("synthetic-old-"))
    _save(engine)
    assert _send(engine, cid).kind == "accepted"
    _save(engine, smtp_host="mail.example.net")
    for _ in range(2):  # saving the same settings again does not move the password there
        wire.clear()
        out = _send(engine, cid)
        assert (out.stage, out.kind, out.reason) == ("before_data", "permanent", smtp.BINDING_REASON)
        assert not _authenticated(wire), "the password never reaches the new host"
        _save(engine, smtp_host="mail.example.net", display_name="Books again")
    monkeypatch.setenv(_env(cid), _password("synthetic-new-"))
    wire.clear()
    out = _send(engine, cid)
    assert out.kind == "accepted" and _authenticated(wire)
    assert wire[-1].host == "mail.example.net"


def test_a_password_set_before_a_host_change_never_reaches_the_new_host(email_on, wire, monkeypatch):
    """Saved with no password; the password then appears but is never sent; the host changes."""
    engine = email_on
    cid = _cid(engine)
    monkeypatch.delenv(_env(cid), raising=False)
    _save(engine)
    monkeypatch.setenv(_env(cid), _password())
    _save(engine, username="eve")
    wire.clear()
    out = _send(engine, cid)
    assert out.reason == smtp.BINDING_REASON and not _authenticated(wire)


def test_a_stored_password_entered_again_after_a_host_change_sends(email_on, wire, memory_store, monkeypatch):
    """The change clears the stored password; the one the owner enters next is for the new host."""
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
    _save(engine, smtp_host="mail.example.net")
    assert secrets_mod.read_secret("smtp_password", cid, consumer="email") is None
    secrets_mod.save_secret(engine, owner["id"], "smtp_password", cid, secret)
    wire.clear()
    out = _send(engine, cid)
    assert out.kind == "accepted" and wire[-1].host == "mail.example.net"

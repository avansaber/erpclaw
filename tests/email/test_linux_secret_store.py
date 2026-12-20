"""A secret store on Linux, in its own folder outside the data folder.

Fails on main, passes after the fix:
- Rule 1: the folder is outside data_root() and outside every export and backup;
  a configured folder inside the data folder is refused.
- Rule 2: the folder is 0700 and its files 0600, owned by the server's user.
  A wrong mode, a wrong owner or a symbolic link refuses (fail closed), nothing read.
- Rule 3: first use must not come back when the store folder is removed: the books
  mark that a binding was made (the existing commit audit, never deleted), and a
  missing store with that mark refuses.
- Rule 4: the environment value stays first; a password saved through the product
  goes into the store as a 0600 file.
- A failed delete of an old file is logged (without its content) and tried again.
- A store that cannot be read refuses the send.
"""
from __future__ import annotations

import json
import logging
import os
import secrets as random
import shutil
import stat
from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy import select

from erpclaw_core import approval_scope, approvals, models as m, plugins, principals
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.db import data_root
from erpclaw_core.outbox import OutboundMessage, ReadCtx
from erpclaw_email import smtp

ARGS = dict(from_address="books@example.test", display_name="Company Books",
            smtp_host="smtp.example.test", port=587, security="starttls",
            username="books", reply_to="reply@example.test")
SAVE_AGAIN = "save_sender_settings_again"


@pytest.fixture(autouse=True)
def secrets_home(monkeypatch, tmp_path):
    """Every test gets its own secrets folder outside its data folder; never the real home."""
    secrets = tmp_path / "secrets"
    monkeypatch.setenv("ERPCLAW_SECRETS_DIR", str(secrets))
    return secrets


@pytest.fixture
def email_on(engine):
    with engine.begin() as conn:
        plugins.disable_plugin(conn, "email_folder")
    plugins.install_plugin(engine, "email")
    return engine


@pytest.fixture
def wire(monkeypatch):
    clients = []

    class _Client:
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

    def connect(*args, **kwargs):
        clients.append(_Client(*args, **kwargs))
        return clients[-1]

    monkeypatch.setattr("erpclaw_email.smtp.ssl.create_default_context", lambda **kw: Mock())
    monkeypatch.setattr("erpclaw_email.smtp.smtplib.SMTP", connect)
    return clients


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
    msg = OutboundMessage(id="6d1f3c2e-0000-4000-8000-000000000159", company_id=cid,
                          message_id="<msg@example.test>", recipient="to@example.test",
                          from_address="books@example.test", from_name="Company Books",
                          reply_to=None, subject="Subject", body="Body")
    settings = ReadCtx(engine, cid, "email")
    try:
        return _deliver(settings, msg)
    finally:
        settings.close()


def _password(prefix="synthetic-") -> str:
    return prefix + random.token_hex(8)


def _authenticated(clients) -> bool:
    return any(c.auth_calls for c in clients)


# --- rule 1: outside the data folder, the exports and the backups -----------------


def test_linux_has_a_file_store_outside_the_data_folder(secrets_home):
    from erpclaw_core import secrets as secrets_mod

    store = secrets_mod._platform_store()
    assert type(store).__name__ == "_LinuxStore", "on Linux every secret uses the file store"
    folder = secrets_mod.secrets_dir()
    assert folder == secrets_home
    assert folder.resolve() != data_root().resolve()
    assert not folder.resolve().is_relative_to(data_root().resolve())
    assert not data_root().resolve().is_relative_to(folder.resolve())


def test_default_folder_follows_xdg_and_stays_outside_data(monkeypatch, tmp_path):
    from erpclaw_core import secrets as secrets_mod

    monkeypatch.delenv("ERPCLAW_SECRETS_DIR", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    folder = secrets_mod.secrets_dir()
    assert folder == tmp_path / "xdg" / "erpclaw" / "secrets"
    assert not folder.resolve().is_relative_to(data_root().resolve())


@pytest.mark.parametrize("inside", ["secrets", "secrets/nested", "."])
@pytest.mark.postgres_only("roles and grants")
def test_a_configured_folder_inside_the_data_folder_is_refused(email_on, monkeypatch, inside):
    from erpclaw_core import secrets as secrets_mod

    engine = email_on
    cid = _cid(engine)
    monkeypatch.setenv("ERPCLAW_SECRETS_DIR", str(data_root() / inside))
    with engine.connect() as conn:
        owner = principals.owner(conn)["id"]
    with pytest.raises(Refusal) as exc:
        secrets_mod.save_secret(engine, owner, "smtp_password", cid, _password())
    assert exc.value.code == "secret_store_unavailable"
    assert secrets_mod.read_secret("smtp_password", cid, consumer="email") is None


def test_backup_and_export_hold_no_secret(email_on, wire, monkeypatch, tmp_path):
    from erpclaw_core import backup as bk, journal_export
    from erpclaw_core import secrets as secrets_mod

    engine = email_on
    cid = _cid(engine)
    monkeypatch.delenv(_env(cid), raising=False)
    with engine.connect() as conn:
        owner = principals.owner(conn)["id"]
    secret = _password()
    _save(engine)
    secrets_mod.save_secret(engine, owner, "smtp_password", cid, secret)
    assert _send(engine, cid).kind == "accepted"
    out = tmp_path / "backup"
    bk.backup(engine, out)
    journal_export.export_journal(engine.connect(), tmp_path / "journal.csv",
                                 from_date="2025-01-01", to_date="2026-12-31")
    seen = "".join(p.read_text(encoding="utf-8", errors="replace")
                   for p in list(out.rglob("*")) + [tmp_path / "journal.csv"] if p.is_file())
    leaked = secret in seen
    assert not leaked
    assert out.resolve().is_relative_to(tmp_path.resolve())


# --- rule 2: 0700, 0600, owned, no symlink; else fail closed -----------------------


def test_the_folder_is_0700_and_its_files_are_0600(email_on, wire, monkeypatch, secrets_home):
    from erpclaw_core import secrets as secrets_mod

    engine = email_on
    cid = _cid(engine)
    monkeypatch.setenv(_env(cid), _password())
    _save(engine)
    assert _send(engine, cid).kind == "accepted"
    assert stat.S_IMODE(secrets_home.stat().st_mode) == 0o700
    assert secrets_home.stat().st_uid == os.geteuid()
    names = sorted(p.name for p in secrets_home.iterdir() if p.is_file())
    assert names, "the store holds the key, the binding and the password files"
    for path in secrets_home.iterdir():
        if path.is_file():
            assert stat.S_IMODE(path.stat().st_mode) == 0o600, path.name
            assert path.stat().st_uid == os.geteuid(), path.name
            assert not path.is_symlink(), path.name


@pytest.mark.parametrize("wrong", ["dir_mode", "file_mode", "dir_symlink", "file_symlink"])
def test_a_wrong_mode_or_a_symlink_refuses_and_nothing_is_read(
        email_on, wire, monkeypatch, tmp_path, secrets_home, wrong):
    from erpclaw_core import secrets as secrets_mod

    engine = email_on
    cid = _cid(engine)
    monkeypatch.delenv(_env(cid), raising=False)
    with engine.connect() as conn:
        owner = principals.owner(conn)["id"]
    secret = _password()
    _save(engine)
    secrets_mod.save_secret(engine, owner, "smtp_password", cid, secret)
    assert _send(engine, cid).kind == "accepted"
    target = None
    if wrong == "dir_mode":
        os.chmod(secrets_home, 0o755)
    elif wrong == "file_mode":
        target = secrets_home / ("erpclaw-v3-smtp-" + cid)
        os.chmod(target, 0o644)
    elif wrong == "dir_symlink":
        link = tmp_path / "link"
        real = tmp_path / "real"
        shutil.move(str(secrets_home), str(real))
        link.symlink_to(real)
        shutil.move(str(link), str(secrets_home))
    else:
        target = secrets_home / ("erpclaw-v3-smtp-" + cid)
        stash = tmp_path / "stash"
        shutil.move(str(target), str(stash))
        target.symlink_to(stash)
    try:
        assert secrets_mod.read_secret("smtp_password", cid, consumer="email") is None
        wire.clear()
        out = _send(engine, cid)
        assert (out.stage, out.kind) == ("before_data", "permanent")
        assert not _authenticated(wire), "no AUTH may follow a refused store"
        with pytest.raises(Refusal) as exc:
            secrets_mod.save_secret(engine, owner, "smtp_password", cid, secret)
        assert exc.value.code == "secret_store_unavailable"
    finally:
        if wrong == "dir_mode":
            os.chmod(secrets_home, 0o700)
        elif wrong == "file_mode":
            os.chmod(target, 0o600)
        elif wrong == "dir_symlink":
            assert secrets_home.is_symlink()
            real = secrets_home.resolve()
            secrets_home.unlink()
            shutil.move(str(real), str(secrets_home))
        else:
            assert target.is_symlink()
            stash = target.resolve()
            target.unlink()
            shutil.move(str(stash), str(target))
    wire.clear()
    assert _send(engine, cid).kind == "accepted" and _authenticated(wire)


def test_a_wrong_owner_refuses(email_on, wire, monkeypatch, secrets_home):
    from erpclaw_core import secrets as secrets_mod

    engine = email_on
    cid = _cid(engine)
    monkeypatch.setenv(_env(cid), _password())
    _save(engine)
    assert _send(engine, cid).kind == "accepted"
    real_euid = os.geteuid()
    monkeypatch.setattr(os, "geteuid", lambda: real_euid + 1 if real_euid < 60000 else 1)
    assert secrets_mod.read_secret("smtp_password", cid, consumer="email") is None
    wire.clear()
    out = _send(engine, cid)
    assert (out.stage, out.kind) == ("before_data", "permanent")
    assert not _authenticated(wire)


# --- rule 3: no first use after the store folder is removed -------------------------


def test_first_use_does_not_come_back_when_the_store_is_removed(email_on, wire, monkeypatch, secrets_home):
    engine = email_on
    cid = _cid(engine)
    monkeypatch.setenv(_env(cid), _password("synthetic-old-"))
    _save(engine)
    assert _send(engine, cid).kind == "accepted"
    with engine.connect() as conn:
        assert conn.execute(select(m.audit_log).where(
            m.audit_log.c.company_id == cid,
            m.audit_log.c.action == "commit:update_email_sender")).first() is not None
    shutil.rmtree(secrets_home)
    for leftover in list(data_root().glob("smtp_password_binding*")):
        if leftover.is_file() or leftover.is_symlink():
            leftover.unlink()
        else:
            shutil.rmtree(leftover)
    wire.clear()
    out = _send(engine, cid)
    assert (out.stage, out.kind, out.reason) == ("before_data", "permanent", SAVE_AGAIN)
    assert not _authenticated(wire), "a missing store with the books' mark refuses"
    _save(engine, display_name="Books again")
    wire.clear()
    assert _send(engine, cid).kind == "accepted" and _authenticated(wire)


def test_first_use_still_binds_without_any_mark(wire, monkeypatch, tmp_path):
    cid = "c0ffee00-0000-4000-8000-000000000159"
    monkeypatch.setenv(_env(cid), _password())

    class Settings:
        def one(self, table, **where):
            return dict(smtp_host="smtp.example.test", port=587, security="starttls", username="books")

    msg = OutboundMessage(id="6d1f3c2e-0000-4000-8000-000000000160", company_id=cid,
                          message_id="<msg-first@example.test>", recipient="to@example.test",
                          from_address="books@example.test", from_name=None, reply_to=None,
                          subject="Subject", body="Body")
    assert _deliver(Settings(), msg).kind == "accepted"


# --- rule 4: env first; saved passwords are 0600 files -------------------------------


def test_environment_stays_first_with_the_file_store(email_on, monkeypatch, secrets_home):
    from erpclaw_core import secrets as secrets_mod

    engine = email_on
    cid = _cid(engine)
    monkeypatch.delenv(_env(cid), raising=False)
    with engine.connect() as conn:
        owner = principals.owner(conn)["id"]
    stored, env = _password("synthetic-stored-"), _password("synthetic-env-")
    _save(engine)
    secrets_mod.save_secret(engine, owner, "smtp_password", cid, stored)
    assert smtp.company_password(cid) == stored
    monkeypatch.setenv(_env(cid), env)
    assert smtp.company_password(cid) == env
    monkeypatch.delenv(_env(cid))
    assert smtp.company_password(cid) == stored
    path = secrets_home / ("erpclaw-v3-smtp-" + cid)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert path.read_text(encoding="utf-8") == stored


# --- a failed delete is logged and tried again ---------------------------------------


def test_a_failed_delete_is_logged_without_content_and_tried_again(
        email_on, wire, monkeypatch, caplog, secrets_home):
    from erpclaw_core import secrets as secrets_mod

    engine = email_on
    cid = _cid(engine)
    secret = _password()
    monkeypatch.setenv(_env(cid), secret)
    _save(engine)
    assert _send(engine, cid).kind == "accepted"
    store_key = (secrets_home / "erpclaw-v3-smtp-binding-key").read_text(encoding="ascii")
    binding_raw = (secrets_home / ("erpclaw-v3-smtp-binding-" + cid)).read_text(encoding="utf-8")
    key_path, binding_path = smtp._key_path(), smtp._binding_path(cid)
    binding_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    key_path.write_text(store_key, encoding="ascii")
    binding_path.write_text(binding_raw, encoding="utf-8")
    caplog.set_level(logging.WARNING)
    real_unlink = Path.unlink
    calls = []

    def fail_once(self, *args, **kwargs):
        if str(self) in (str(key_path), str(binding_path)) and str(self) not in calls:
            calls.append(str(self))
            raise PermissionError("synthetic delete failure")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_once)
    assert _send(engine, cid).kind == "accepted"
    assert key_path.exists() or binding_path.exists(), "the first delete failed as arranged"
    assert "will retry" in caplog.text
    for value in (secret, store_key, binding_raw, json.loads(binding_raw)["password_hmac"]):
        assert value not in caplog.text
    monkeypatch.setattr(Path, "unlink", real_unlink)
    assert _send(engine, cid).kind == "accepted"
    assert not key_path.exists() and not binding_path.exists(), "the next start tried again"


# --- a store that cannot be read refuses the send -------------------------------------


def test_a_store_that_cannot_be_read_refuses_the_send(email_on, wire, monkeypatch, secrets_home):
    engine = email_on
    cid = _cid(engine)
    monkeypatch.setenv(_env(cid), _password())
    _save(engine)
    assert _send(engine, cid).kind == "accepted"
    os.chmod(secrets_home, 0o000)
    try:
        wire.clear()
        out = _send(engine, cid)
        assert (out.stage, out.kind, out.reason) == ("before_data", "permanent", SAVE_AGAIN)
        assert not _authenticated(wire)
    finally:
        os.chmod(secrets_home, 0o700)
    wire.clear()
    assert _send(engine, cid).kind == "accepted" and _authenticated(wire)


def test_a_store_that_cannot_be_written_refuses_first_use(wire, monkeypatch, tmp_path):
    cid = "c0ffee00-0000-4000-8000-000000000161"
    monkeypatch.setenv(_env(cid), _password())
    blocker = tmp_path / "a-file"
    blocker.write_text("not a folder", encoding="utf-8")
    monkeypatch.setenv("ERPCLAW_SECRETS_DIR", str(blocker / "secrets"))

    class Settings:
        def one(self, table, **where):
            return dict(smtp_host="smtp.example.test", port=587, security="starttls", username="books")

    msg = OutboundMessage(id="6d1f3c2e-0000-4000-8000-000000000162", company_id=cid,
                          message_id="<msg-nowrite@example.test>", recipient="to@example.test",
                          from_address="books@example.test", from_name=None, reply_to=None,
                          subject="Subject", body="Body")
    out = _deliver(Settings(), msg)
    assert (out.stage, out.kind, out.reason) == ("before_data", "permanent", SAVE_AGAIN)
    assert not _authenticated(wire)

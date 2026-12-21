"""One verified SMTP session, fenced by core's committed data mark.

Connection settings use ReadCtx.one('email_sender'): smtp_host, port, security,
username. No secret belongs in that table.
Passwords are resolved at send time from the company's environment or core's OS store.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import logging
import os
import secrets
import smtplib
import ssl
import subprocess
import sys
from email import policy
from email.message import EmailMessage
from email.utils import format_datetime, formataddr
from pathlib import Path
from typing import Callable
from uuid import UUID

from erpclaw_core import files as core_files
from erpclaw_core import secrets as core_secrets
from erpclaw_core.common import Refusal
from erpclaw_core.db import data_root
from erpclaw_core.outbox import OutboundMessage, ReadCtx, SendOutcome
from erpclaw_core.secrets import read_secret

log = logging.getLogger(__name__)


TIMEOUT = 20  # comfortably below core's five-minute claim lease
MAX_MAIL_SIZE = 10 * 1024 * 1024  # 10 MB of attached files in one mail


def _canonical_company_id(company_id: str) -> bool:
    try:
        return isinstance(company_id, str) and str(UUID(company_id)) == company_id
    except ValueError:
        return False


def company_password(company_id: str, *, _runner=None) -> str | None:
    """Resolve one company's secret without exposing subprocess output or errors."""
    if isinstance(company_id, str):
        company_id = str.__str__(company_id)
    if not _canonical_company_id(company_id):
        return None
    return read_secret("smtp_password", company_id, consumer="email", prefer_smtp_environment=True,
                       _runner=_runner)


# The host and user a password belongs to. An environment password cannot be
# cleared by the books, so the binding of company -> (host, user, password HMAC)
# is kept outside the books. A stored password is cleared on a host or user
# change; this binding stops an environment password from going to another host
# or user. The password is kept neither in clear nor as a plain hash: only an
# HMAC-SHA256 under a random server key. The key and the binding records live in
# the system secret store, next to the password, so that neither the data folder
# nor a file copy matters; they are never logged, shown or returned. A key or a
# binding found in the old files is moved into the store once and the files are
# deleted. Where this OS has no secret store, the files under the engine home
# hold them, as before: the key in its own owner-only file beside the binding
# folder, never in the books or a binding file.
#
# The binding fails closed. Once a key or a binding exists, a binding that
# is missing, cannot be read, was made under another key, or cannot be written
# when it must change means no send: the owner saves the sender settings again,
# which writes the binding. Every failure to read or write the store fails
# closed the same way. Only with no key and no binding anywhere (nothing was
# ever bound) does the first password bind to the current host and user.
BINDING_REASON = "password_for_other_host"
BINDING_TEXT = ("The mail password belongs to another host or user. "
                "Enter it again for the current settings, then send again.")
SAVE_AGAIN_REASON = "save_sender_settings_again"
SAVE_AGAIN_TEXT = ("The record of the host and user the mail password belongs to is missing, "
                   "or cannot be read or written. Save the email sender settings again, then send again.")
_KEY_BYTES = 32
_BINDING_VERSION = 2


class _BindingUnusable(Exception):
    """A key or binding that is missing, unreadable or unwritable where one must be: no send."""


def _binding_folder() -> Path:
    return data_root() / "smtp_password_binding"


def _key_path() -> Path:
    # Beside the binding folder, not in it: removing the folder keeps the key,
    # so every binding that went with it is then missing, not a first use.
    return data_root() / "smtp_password_binding.key"


def _binding_path(company_id: str) -> Path:
    if not _canonical_company_id(company_id):
        raise _BindingUnusable
    return _binding_folder() / (company_id + ".json")


def _parse_key(raw: bytes) -> bytes:
    try:
        key = bytes.fromhex(raw.decode("ascii"))
    except (UnicodeError, ValueError):
        raise _BindingUnusable from None
    if len(key) != _KEY_BYTES:
        raise _BindingUnusable
    return key


def _read_key() -> bytes | None:
    """The server key; None when none was ever made. A key that cannot be read is unusable."""
    try:
        raw = _key_path().read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        raise _BindingUnusable from None
    return _parse_key(raw)


def _owner_only_file(path: Path, data: bytes, *, exclusive: bool) -> None:
    """Write data to a new owner-only file. exclusive: fail if path exists, else replace it atomically."""
    target = path if exclusive else path.with_name(f"{path.name}.{secrets.token_hex(8)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(target, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if not exclusive:
            os.replace(target, path)
    except BaseException:
        try:
            target.unlink()
        except OSError:
            pass
        raise


def _new_key(*, replace_unusable: bool) -> bytes:
    """Make the server key once. A key another process made first wins. With
    replace_unusable (a save of the sender settings), an unusable key is replaced,
    which leaves every binding made under it unusable until its own save."""
    key = secrets.token_bytes(_KEY_BYTES)
    path = _key_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _owner_only_file(path, key.hex().encode("ascii"), exclusive=True)
        return key
    except FileExistsError:
        pass
    except OSError:
        raise _BindingUnusable from None
    try:
        found = _read_key()
    except _BindingUnusable:
        if not replace_unusable:
            raise
        found = None
    if found is not None:
        return found
    if not replace_unusable:
        raise _BindingUnusable
    try:
        _owner_only_file(path, key.hex().encode("ascii"), exclusive=False)
    except OSError:
        raise _BindingUnusable from None
    return key


def _key_id(key: bytes) -> str:
    """Names the key a binding was made under, without revealing it."""
    return hmac.new(key, b"erpclaw smtp password binding key", hashlib.sha256).hexdigest()[:16]


def _password_hmac(key: bytes, company_id: str, password: str) -> str:
    """HMAC-SHA256 of the company's password under the server key; never a plain hash."""
    # surrogatepass: any str hashes; a password that is not valid UTF-8 fails later, at AUTH.
    message = b"\0".join((b"erpclaw smtp password", company_id.encode("ascii"),
                          password.encode("utf-8", "surrogatepass")))
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def _is_hex64(value) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _checked_binding(data, key: bytes) -> dict:
    """A parsed binding value, checked. One that is not well formed or was made under another key is unusable."""
    if not isinstance(data, dict) or data.get("version") != _BINDING_VERSION:
        raise _BindingUnusable
    host, user, digest = data.get("smtp_host"), data.get("username"), data.get("password_hmac")
    if not isinstance(host, str) or not isinstance(user, str) or not (digest is None or _is_hex64(digest)):
        raise _BindingUnusable
    if data.get("key_id") != _key_id(key):
        raise _BindingUnusable
    return {"smtp_host": host, "username": user, "password_hmac": digest}


def _read_binding(company_id: str, key: bytes) -> dict | None:
    """The company's binding; None when it has none. A binding that cannot be read,
    is not well formed or was made under another key is unusable."""
    try:
        raw = _binding_path(company_id).read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        raise _BindingUnusable from None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError):
        raise _BindingUnusable from None
    return _checked_binding(data, key)


def _write_binding(company_id: str, key: bytes, host: str, username: str, digest: str | None) -> None:
    """Record (host, username) and the password's HMAC, or None while no password is set."""
    path = _binding_path(company_id)
    try:
        data = json.dumps({"version": _BINDING_VERSION, "key_id": _key_id(key), "smtp_host": host,
                           "username": username, "password_hmac": digest}, sort_keys=True).encode("utf-8")
    except (UnicodeError, ValueError):
        raise _BindingUnusable from None
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _owner_only_file(path, data, exclusive=False)
    except OSError:
        raise _BindingUnusable from None


def _absent(path: Path) -> bool:
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def _remove_migrated_binding_file(company_id: str) -> None:
    """Delete a binding file moved into the store, and its folder when it is empty.

    A failed delete is logged without the file's content and tried again on the
    next store read (the next send or save after a restart).
    """
    try:
        _binding_path(company_id).unlink()
    except FileNotFoundError:
        pass
    except (OSError, _BindingUnusable):
        log.warning("smtp_binding_delete_retry: could not delete an old binding file; will retry at next start")
        return
    try:
        _binding_folder().rmdir()
    except OSError:
        pass


def _retry_old_binding_delete(company_id: str) -> None:
    """Delete a leftover old binding file now that the store holds the binding.

    A failure is logged without content and left for the next read; the send
    still goes (the store has the binding).
    """
    try:
        old = _binding_path(company_id)
    except _BindingUnusable:
        return
    try:
        if not os.path.lexists(old):
            return
    except OSError:
        return
    try:
        old.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        log.warning("smtp_binding_delete_retry: could not delete an old binding file; will retry at next start")
        return
    try:
        _binding_folder().rmdir()
    except OSError:
        pass


def _retry_old_key_delete() -> None:
    """Delete a leftover old key file now that the store holds the key, logging
    a failure without content for the next read."""
    try:
        if not os.path.lexists(_key_path()):
            return
    except OSError:
        return
    try:
        _key_path().unlink()
    except FileNotFoundError:
        pass
    except OSError:
        log.warning("smtp_binding_delete_retry: could not delete the old key file; will retry at next start")


def _sender_was_saved(settings, company_id: str) -> bool:
    """Whether the books mark that sender settings were saved for the company.

    The mark is the existing commit audit entry, which the books keep and never
    delete, so no migration is needed. Every save writes the binding (or reports
    that it could not), so a missing store with this mark refuses instead of a
    first use. Mocks without a books connection have no mark (first use allowed).
    A books error refuses first use (fail closed). Never logs a secret.
    """
    conn = getattr(settings, "_conn", None)
    if conn is None:
        return False
    try:
        from sqlalchemy import select

        from erpclaw_core import models as m

        row = conn.execute(select(m.audit_log.c.id).where(
            m.audit_log.c.company_id == company_id,
            m.audit_log.c.action == "commit:update_email_sender").limit(1)).first()
        return row is not None
    except Exception:
        log.warning("smtp_binding_mark_unreadable: could not check the books' mark; refusing first use")
        return True


def _nothing_bound_here() -> bool:
    """True only when this data folder holds no key and no binding folder: nothing was ever bound."""
    return _absent(_key_path()) and _absent(_binding_folder())


_STORE_KEY_ITEM = "erpclaw-v3-smtp-binding-key"


def _store_binding_item(company_id: str) -> str:
    if not _canonical_company_id(company_id):
        raise _BindingUnusable
    return "erpclaw-v3-smtp-binding-" + company_id


def _usable_store():
    """The system secret store for binding records, or None where this OS has none.

    The binding is machine state, not a secret the owner manages: it is read and
    written at send time with no principal, beside the password. Core hands out
    a handle for the executing email company's records only, inside an email
    callback; a call from anywhere else fails closed. Where the OS has no store,
    the files under the data folder hold the binding.
    """
    try:
        return core_secrets.binding_store()
    except Exception:
        raise _BindingUnusable from None


def _parse_stored_key(value) -> bytes:
    if not isinstance(value, str):
        raise _BindingUnusable
    try:
        raw = value.encode("ascii")
    except UnicodeError:
        raise _BindingUnusable from None
    return _parse_key(raw)


def _store_read_key(store) -> bytes | None:
    """The server key from the store; None when none is anywhere. A key found in
    the old file is moved into the store once and the file is deleted; a failed
    delete is logged without content and tried again on the next read. A store
    that cannot be read, and a key that cannot be parsed, are unusable."""
    try:
        value = store.read(_STORE_KEY_ITEM)
    except Exception:
        raise _BindingUnusable from None
    if value is not None:
        key = _parse_stored_key(value)
        _retry_old_key_delete()
        return key
    key = _read_key()
    if key is None:
        return None
    try:
        store.write(_STORE_KEY_ITEM, key.hex())
    except Exception:
        raise _BindingUnusable from None
    try:
        _key_path().unlink()
    except FileNotFoundError:
        pass
    except OSError:
        log.warning("smtp_binding_delete_retry: could not delete the old key file; will retry at next start")
    return key


def _store_new_key(store) -> bytes:
    """Make the server key in the store. The store has no exclusive create: after
    writing, the key is read back, so a key another process wrote first wins. A
    lost race only fails closed until a save, never sends."""
    key = secrets.token_bytes(_KEY_BYTES)
    try:
        store.write(_STORE_KEY_ITEM, key.hex())
        return _parse_stored_key(store.read(_STORE_KEY_ITEM))
    except _BindingUnusable:
        raise
    except Exception:
        raise _BindingUnusable from None


def _store_write_binding(store, company_id: str, key: bytes, host: str, username: str,
                         digest: str | None) -> None:
    """Record (host, username) and the password's HMAC in the store, in the same
    shape as the file, so a move from the old files is byte-identical."""
    try:
        data = json.dumps({"version": _BINDING_VERSION, "key_id": _key_id(key), "smtp_host": host,
                           "username": username, "password_hmac": digest}, sort_keys=True)
    except (UnicodeError, ValueError):
        raise _BindingUnusable from None
    try:
        store.write(_store_binding_item(company_id), data)
    except Exception:
        raise _BindingUnusable from None


def _store_read_binding(store, company_id: str, key: bytes) -> dict | None:
    """The company's binding from the store; None when it has none anywhere. A
    binding found in the old file is moved into the store once and the file is
    deleted; a failed delete is logged without content and tried again on the
    next read. One made under another key is unusable, as is a store that cannot
    be read."""
    try:
        value = store.read(_store_binding_item(company_id))
    except Exception:
        raise _BindingUnusable from None
    if value is None:
        binding = _read_binding(company_id, key)
        if binding is None:
            return None
        _store_write_binding(store, company_id, key, binding["smtp_host"],
                             binding["username"], binding["password_hmac"])
        _remove_migrated_binding_file(company_id)
        return binding
    if not isinstance(value, str):
        raise _BindingUnusable
    try:
        data = json.loads(value)
    except ValueError:
        raise _BindingUnusable from None
    binding = _checked_binding(data, key)
    _retry_old_binding_delete(company_id)
    return binding


def _store_nothing_bound(store, company_id: str) -> bool:
    """True only when no binding for the company is in the store or the old files."""
    try:
        value = store.read(_store_binding_item(company_id))
    except Exception:
        raise _BindingUnusable from None
    if value is not None:
        return False
    return _absent(_binding_path(company_id))


def _allows_with_binding(key: bytes, binding: dict, company_id: str, host: str, username: str,
                         password: str, write) -> SendOutcome | None:
    """None when the password may go to (host, username); else a before_data permanent refusal.

    A binding saved with no password binds the first password to its own host and
    user. A changed password value re-binds to the current host and user. The same
    password for another host or user is refused before AUTH, so it is never sent
    there. write records the new binding in the store or the files.
    """
    digest = _password_hmac(key, company_id, password)
    same_place = binding["smtp_host"] == host and binding["username"] == username
    if binding["password_hmac"] is None:
        if not same_place:
            raise _BindingUnusable
        write(company_id, key, host, username, digest)
        return None
    if hmac.compare_digest(binding["password_hmac"], digest):
        if same_place:
            return None
        return SendOutcome("before_data", "permanent", None, BINDING_TEXT, reason=BINDING_REASON)
    write(company_id, key, host, username, digest)
    return None


def _binding_allows(company_id: str, host: str, username: str, password: str,
                    settings=None) -> SendOutcome | None:
    """None when the password may go to (host, username); else a before_data permanent refusal.

    Any binding that is missing, unreadable or cannot be written is refused
    with SAVE_AGAIN_REASON: the owner saves the sender settings again. A first
    use with the books' mark (sender settings were saved) refuses instead of
    binding fresh: the store folder was removed, so the owner saves again.
    """
    try:
        store = _usable_store()
        if store is None:
            key = _read_key()
            if key is None:
                if not _nothing_bound_here():
                    raise _BindingUnusable
                if settings is not None and _sender_was_saved(settings, company_id):
                    raise _BindingUnusable
                key = _new_key(replace_unusable=False)
                _write_binding(company_id, key, host, username, _password_hmac(key, company_id, password))
                return None
            binding = _read_binding(company_id, key)
            if binding is None:
                raise _BindingUnusable
            return _allows_with_binding(key, binding, company_id, host, username, password, _write_binding)
        key = _store_read_key(store)
        if key is None:
            if not _store_nothing_bound(store, company_id):
                raise _BindingUnusable
            if settings is not None and _sender_was_saved(settings, company_id):
                raise _BindingUnusable
            key = _store_new_key(store)
            _store_write_binding(store, company_id, key, host, username,
                                 _password_hmac(key, company_id, password))
            return None
        binding = _store_read_binding(store, company_id, key)
        if binding is None:
            raise _BindingUnusable
        return _allows_with_binding(key, binding, company_id, host, username, password,
                                    lambda *args: _store_write_binding(store, *args))
    except _BindingUnusable:
        return SendOutcome("before_data", "permanent", None, SAVE_AGAIN_TEXT, reason=SAVE_AGAIN_REASON)


def bind_saved_sender(company_id: str, host: str, username: str, old: tuple[str, str] | None,
                      password: str | None) -> bool:
    """At an approved save of the sender settings: record the host and user the password belongs to.

    old is the (host, username) before this save, or None for the first save;
    password is the one the next send would use, read after the save cleared a
    stored one. A password already bound keeps its binding. A password that
    outlives a host or user change stays bound to the old host and user, so it
    never goes to the new ones. Else the password, or "none yet" when there is
    none, is bound to the saved host and user. False when the binding could not
    be written: the send then refuses until a save writes it.
    """
    try:
        store = _usable_store()
    except _BindingUnusable:
        return False
    if store is None:
        return _bind_saved_sender_in_files(company_id, host, username, old, password)
    moved = old is not None and tuple(old) != (host, username)
    try:
        try:
            key = _store_read_key(store)
        except _BindingUnusable:
            key = None
        if key is None:
            key = _store_new_key(store)
        try:
            binding = _store_read_binding(store, company_id, key)
        except _BindingUnusable:
            binding = None
        if not password:
            if binding is not None and binding["password_hmac"] is not None and not moved:
                return True
            _store_write_binding(store, company_id, key, host, username, None)
            return True
        digest = _password_hmac(key, company_id, password)
        if binding is not None and binding["password_hmac"] is not None \
                and hmac.compare_digest(binding["password_hmac"], digest):
            return True
        bound_host, bound_user = old if moved else (host, username)
        _store_write_binding(store, company_id, key, bound_host, bound_user, digest)
        return True
    except _BindingUnusable:
        # Neither the store copy nor the old file may be trusted after a save
        # that could not write: without them the send refuses until a save succeeds.
        try:
            store.delete(_store_binding_item(company_id))
        except Exception:
            pass
        _remove_migrated_binding_file(company_id)
        return False


def _bind_saved_sender_in_files(company_id: str, host: str, username: str, old: tuple[str, str] | None,
                                password: str | None) -> bool:
    """bind_saved_sender where this OS has no secret store: the files hold the binding."""
    moved = old is not None and tuple(old) != (host, username)
    try:
        try:
            key = _read_key()
        except _BindingUnusable:
            key = None
        if key is None:
            key = _new_key(replace_unusable=True)
        try:
            binding = _read_binding(company_id, key)
        except _BindingUnusable:
            binding = None
        if not password:
            if binding is not None and binding["password_hmac"] is not None and not moved:
                return True
            _write_binding(company_id, key, host, username, None)
            return True
        digest = _password_hmac(key, company_id, password)
        if binding is not None and binding["password_hmac"] is not None \
                and hmac.compare_digest(binding["password_hmac"], digest):
            return True
        bound_host, bound_user = old if moved else (host, username)
        _write_binding(company_id, key, bound_host, bound_user, digest)
        return True
    except _BindingUnusable:
        # A binding that could not be rewritten must not stay as it was: without
        # it the send refuses until a save succeeds.
        try:
            _binding_path(company_id).unlink()
        except (OSError, _BindingUnusable):
            pass
        return False


def _text(reply: bytes | str, password: str, username: str) -> str:
    """First reply line only, with raw and SMTP AUTH encodings of the secret removed."""
    text = reply.decode("utf-8", errors="replace") if isinstance(reply, bytes) else reply
    if password:
        tokens = [password]
        for value in (password, f"\0{username}\0{password}", f"{username}\0{username}\0{password}"):
            try:
                tokens.append(base64.b64encode(value.encode("utf-8")).decode("ascii"))
            except UnicodeError:
                # Invalid local Unicode must not make error sanitization fail.
                pass
        for token in sorted(tokens, key=len, reverse=True):
            text = text.replace(token, "[redacted]")
    return (text.splitlines() or [""])[0][:200]


def _login_utf8(client: smtplib.SMTP, username: str, password: str) -> None:
    """Use smtplib's mechanism preference and fallback, with UTF-8 AUTH bytes.

    SMTP.auth/login encode callbacks as ASCII. Keep their initial responses,
    challenge limit and success codes, but encode credentials before base64.
    """
    user, secret = username.encode("utf-8"), password.encode("utf-8")
    if not client.has_extn("auth"):
        raise smtplib.SMTPNotSupportedError("SMTP AUTH is not supported")
    advertised = client.esmtp_features["auth"].split()
    preferred = ["PLAIN", "LOGIN"]
    if getattr(smtplib, "_have_cram_md5_support", True):
        preferred.insert(0, "CRAM-MD5")
    mechanisms = [name for name in preferred if name in advertised]
    if not mechanisms:
        raise smtplib.SMTPNotSupportedError("No suitable SMTP AUTH mechanism")
    for mechanism in mechanisms:
        plain = b"\0" + user + b"\0" + secret
        initial = plain if mechanism == "PLAIN" else user
        arguments = mechanism
        if mechanism != "CRAM-MD5":
            arguments += " " + base64.b64encode(initial).decode("ascii")
        code, reply = client.docmd("AUTH", arguments)
        challenges = 0 if mechanism == "CRAM-MD5" else 1
        while code == 334:
            challenges += 1
            if mechanism == "CRAM-MD5":
                digest = hmac.new(secret, base64.decodebytes(reply), "md5").hexdigest()
                response = user + b" " + digest.encode("ascii")
            else:
                response = plain if mechanism == "PLAIN" else secret
            code, reply = client.docmd(base64.b64encode(response).decode("ascii"))
            if challenges > 5:
                raise smtplib.SMTPException("Too many SMTP AUTH challenges")
        if code in {235, 503}:
            return
        last_error = smtplib.SMTPAuthenticationError(code, reply)
    raise last_error


def _envelope(address: str) -> str:
    local, domain = address.rsplit("@", 1)
    return f"{local}@{domain.encode('idna').decode('ascii')}"


def _attachments_sendable(attachments: tuple) -> bool:
    """Whether the parts may go out: at most 10 MB together, each what its media type claims, no active PDF."""
    if sum(len(a.data) for a in attachments) > MAX_MAIL_SIZE:
        return False
    for a in attachments:
        try:
            sniffed = core_files.sniff_media_type(a.data)
            if sniffed == core_files.PDF_TYPE:
                core_files.check_pdf(a.data)
        except Refusal:
            return False
        if sniffed != a.media_type:
            return False
    return True


def _message(msg: OutboundMessage) -> bytes:
    mail = EmailMessage(policy=policy.SMTP)
    mail["To"] = _envelope(msg.recipient)
    mail["From"] = formataddr((msg.from_name or "", _envelope(msg.from_address)))
    if msg.reply_to:
        mail["Reply-To"] = _envelope(msg.reply_to)
    mail["Subject"] = msg.subject
    mail["Message-ID"] = msg.message_id
    mail["Date"] = format_datetime(dt.datetime.now(dt.timezone.utc))
    mail.set_content(msg.body, cte="quoted-printable")
    for a in msg.attachments:
        maintype, _, subtype = a.media_type.partition("/")
        mail.add_attachment(a.data, maintype=maintype, subtype=subtype, filename=a.name)
    return mail.as_bytes()


def send_message(settings: ReadCtx, msg: OutboundMessage, mark_data: Callable[[], bool], *,
                 password: Callable[[], str | None] | None = None, _test_ca: str | None = None) -> SendOutcome:
    """Send the approved text and headers; never build owner-facing explanations.

    password is a send-time secret accessor, not a row value. _test_ca is PEM
    trust material supplied only by local tests; no settings field can alter
    certificate or hostname verification. By default, resolve the company's secret.
    """
    client = None
    marked = False
    secret = ""
    username = ""
    reason = "unreachable"

    def outcome(kind: str, code: int | None = None, reply: bytes = b"", why: str | None = None) -> SendOutcome:
        return SendOutcome("after_data" if marked else "before_data", kind, code,
                           _text(reply, secret, username), reason=why)

    def refused(code: int, reply: bytes) -> SendOutcome:
        if 400 <= code < 600:
            return outcome("temporary" if code < 500 else "permanent", code, reply, reason)
        return outcome("no_answer" if marked else "permanent", why=reason)

    try:
        if not msg.from_address:  # approved with no sender: none is put in its place
            return outcome("permanent", why="no_sender")
        if msg.attachments and not _attachments_sendable(msg.attachments):
            return outcome("permanent", why="message_refused")
        if not _canonical_company_id(msg.company_id):
            return outcome("permanent", why="password_missing")
        config = settings.one("email_sender")
        if config is None:
            return outcome("permanent", why="unreachable")
        security = config["security"]
        if security not in {"starttls", "tls"}:
            return outcome("permanent", why="tls_unavailable")
        host, port, username = config["smtp_host"], config["port"], config["username"]
        # Build before connecting: attachments, header errors and unsupported
        # envelopes must never consume a data mark or partially send a message.
        reason = "message_refused"
        payload = _message(msg)
        sender, recipient = _envelope(msg.from_address), _envelope(msg.recipient)
        sender.encode("ascii")
        recipient.encode("ascii")
        context = ssl.create_default_context(cadata=_test_ca)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        reason = "unreachable"
        # A fixed local EHLO name also avoids a host-name lookup by smtplib.
        if security == "tls":
            client = smtplib.SMTP_SSL(host, port, local_hostname="localhost", timeout=TIMEOUT, context=context)
        else:
            client = smtplib.SMTP(host, port, local_hostname="localhost", timeout=TIMEOUT)
        code, reply = client.ehlo()
        if code != 250:
            return refused(code, reply)
        if security == "starttls":
            reason = "tls_unavailable"
            if not client.has_extn("starttls"):
                return outcome("permanent", why=reason)
            client.starttls(context=context)
            code, reply = client.ehlo()
            if code != 250:
                return refused(code, reply)
        # No AUTH or secret access can precede the verified TLS handshake.
        reason = "password_missing"
        try:
            secret = password() if password is not None else company_password(msg.company_id)
        except Exception:
            return outcome("permanent", why=reason)
        if not isinstance(secret, str) or not secret:
            secret = ""
            return outcome("permanent", why=reason)
        if password is None:
            # Only resolved passwords (environment or store) are bound to a host
            # and user; an explicit test accessor bypasses the binding.
            bound = _binding_allows(msg.company_id, host, username, secret, settings)
            if bound is not None:
                return bound
        reason = "unreachable"
        try:
            _login_utf8(client, username, secret)
        except smtplib.SMTPAuthenticationError as exc:
            # Only a server AUTH reply can mean the password was refused.
            reason = "password_refused"
            return refused(exc.smtp_code, exc.smtp_error)
        reason = "recipient_refused"
        code, reply = client.mail(sender)
        if code != 250:
            return refused(code, reply)
        code, reply = client.rcpt(recipient)
        if code not in {250, 251}:
            return refused(code, reply)
        # A raised callback may have committed: conservatively treat it as
        # marked. A False return is the explicit fence that forbids DATA.
        marked = True
        if mark_data() is not True:
            marked = False
            return outcome("lost_ownership")
        reason = "message_refused"
        code, reply = client.data(payload)
        if code == 250:
            return outcome("accepted", code, reply)
        return refused(code, reply)
    except ssl.SSLCertVerificationError:
        return outcome("permanent", why="certificate_unverified")
    except ssl.SSLError:
        return outcome("no_answer" if marked else "temporary", why="unreachable")
    except smtplib.SMTPResponseException as exc:
        return refused(exc.smtp_code, exc.smtp_error)
    except (OSError, smtplib.SMTPServerDisconnected):
        return outcome("no_answer" if marked else "temporary", why="unreachable")
    except Exception:
        # Exceptions can contain passwords (including accessor failures and
        # reflected server text). Do not log, stringify or propagate them.
        return outcome("no_answer" if marked else "permanent", why=reason)
    finally:
        if client is not None:
            try:
                client.quit()
            except Exception:
                pass  # a QUIT failure cannot change the known DATA result
            finally:
                try:
                    client.close()
                except Exception:
                    pass

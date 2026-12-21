"""The fixed credential boundary for mail and hosted models.

Values live only in memory and the current OS account's credential store. The
public mutation helpers own their books transaction; only metadata is audited.
First-party consumers are trusted in process: the consumer check prevents an
accidental cross-read, not impersonation by arbitrary Python in this process.
"""
from __future__ import annotations

import ctypes
import logging
import os
import secrets as random
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from uuid import UUID

from sqlalchemy import select

from . import approval_scope, models as m, principals
from .common import Refusal, audit, company_ctx
from .db import data_root
from .plugin_text import say

log = logging.getLogger(__name__)


# Reviewed, shipped profiles only; callers and plugins cannot supply store names.
MODEL_ITEMS = MappingProxyType({})


class SecretValue:
    """An in-memory value whose ordinary string/repr never reveals its contents."""

    __slots__ = ("_value",)

    def __init__(self, value: str):
        self._value = value

    def __repr__(self):
        return "SecretValue(<redacted>)"

    __str__ = __repr__


def _plain_str(value) -> str | None:
    """The true text of a string as an exact str, or None for a non-string.

    str.__str__ bypasses a subclass __str__ override, so a name that reports a
    false prefix still checks and reaches a backend under its true content.
    """
    return str.__str__(value) if isinstance(value, str) else None


def _canonical_company(company_id) -> bool:
    try:
        return type(company_id) is str and str(UUID(company_id)) == company_id
    except ValueError:
        return False


def _item(secret, target) -> str:
    secret = _plain_str(secret)
    target = _plain_str(target)
    if secret == "smtp_password" and _canonical_company(target):
        return "erpclaw-v3-smtp-" + target
    if secret == "model_key" and target is not None and target in MODEL_ITEMS:
        return MODEL_ITEMS[target]
    raise Refusal("That secret or destination does not exist.", "not_found")


def _executing_company(app: str) -> str | None:
    """The company's ID belongs to the live callback, not to copied attribution."""
    current = approval_scope._running.get(approval_scope._execution())
    return current.company_id if current is not None and current.name == app else None


def _email_company() -> str:
    company = _plain_str(_executing_company("email"))
    if not _canonical_company(company):
        raise Refusal("This consumer may not read that secret.", "forbidden")
    return company


@dataclass(frozen=True)
class _Destination:
    secret: str
    target: str
    item: str
    company_ids: tuple[str, ...]
    principal_id: str


def check_manage_secrets(conn, principal_id: str, secret: str, target: str) -> _Destination:
    """Validate the fixed destination and current grants, before any store access.

    Routes may call this for a read-only preflight. Mutations call it again in
    their own transaction, reloading and locking the authenticated principal so
    revocation/disable cannot race a write. Model credentials require every
    company's grant, including companies whose setup is still pending.
    """
    secret = _plain_str(secret)
    target = _plain_str(target)
    item = _item(secret, target)
    companies = tuple(conn.execute(select(m.company.c.id).order_by(m.company.c.id)).scalars())
    if not companies or (secret == "smtp_password" and target not in companies):
        raise Refusal("That secret or destination does not exist.", "not_found")
    required = (target,) if secret == "smtp_password" else companies
    principal = principals.by_id(conn, principal_id, lock=True)
    for company in required:
        principals.require(conn, principal, company, "manage_secrets")
    return _Destination(secret, target, item, required, principal["id"])


def validate_secret_value(value) -> SecretValue:
    """Field-only validation for the future route's 422 handler; never echo input."""
    valid = isinstance(value, str) and 1 <= len(value) <= 4096
    encoded = None
    if valid:
        try:
            encoded = value.encode("utf-8")
        except UnicodeError:
            valid = False
    if not valid:
        raise Refusal("The value field must contain 1 to 4096 characters.", "invalid_secret", field="value")
    if sys.platform == "win32" and len(encoded) > 2560:
        raise Refusal("The value is too long for this operating system's credential store.",
                      "invalid_secret", field="value")
    return SecretValue(value)


def _unavailable():
    return Refusal("The operating system credential store is unavailable.",
                   "secret_store_unavailable")


def _store_operation(operation, *args):
    # Raise outside the exception handler: no captured backend exception (which
    # may contain a value) remains in the public exception's context or cause.
    try:
        return True, operation(*args)
    except Exception:
        return False, None


def _refuse_in_an_app() -> None:
    """The route helpers are core's own: refused while an app's code runs, in work copied from it too."""
    if approval_scope.running_app() is not None:
        raise Refusal(say("plugin_boundary_failed"), "forbidden")


def _audit_change(conn, destination: _Destination, action: str):
    # A model item is shared across books. Use an existing company as its audit
    # anchor, as for other books-wide administration, and name the profile in detail.
    ctx = company_ctx(conn, actor=destination.principal_id, company_id=destination.company_ids[0])
    audit(ctx, action, "secret", detail={"secret": destination.secret, "for": destination.target})


def save_secret(engine, principal_id: str, secret: str, target: str, value) -> dict:
    """Route call: save_secret(engine, authenticated_id, secret, target, value).

    Unknown destinations and missing grants never access the store. Stage the
    metadata audit before the OS write so an insert refusal cannot change a
    credential. A failed OS write rolls the audit transaction back. OS stores
    and PostgreSQL cannot share an atomic commit; callers must report a commit
    failure as an uncertain save and never automatically retry it.
    """
    _refuse_in_an_app()
    with engine.begin() as conn:
        destination = check_manage_secrets(conn, principal_id, secret, target)
        wrapped = validate_secret_value(value)
        _audit_change(conn, destination, "set_secret")
        ok, _ = _store_operation(lambda: _platform_store().write(destination.item, wrapped._value))
        if not ok:
            raise _unavailable()
    return {"saved": True}


def remove_secret(engine, principal_id: str, secret: str, target: str) -> dict:
    """Route call: remove_secret(engine, authenticated_id, secret, target)."""
    _refuse_in_an_app()
    with engine.begin() as conn:
        destination = check_manage_secrets(conn, principal_id, secret, target)
        _audit_change(conn, destination, "remove_secret")
        ok, _ = _store_operation(lambda: _platform_store().delete(destination.item))
        if not ok:
            raise _unavailable()
    return {"removed": True}


def remove_secret_in_commit(conn, principal_id: str, secret: str, target: str) -> bool:
    """Delete one stored secret in the caller's transaction, for a settings commit that clears it.

    Validates the destination and grants and audits remove_secret like remove_secret. A missing
    item or an unavailable store is not an error: nothing remains to clear. Returns True when the
    store confirmed the deletion.
    """
    company = _email_company()
    secret = _plain_str(secret)
    target = _plain_str(target)
    principal_id = _plain_str(principal_id)
    scope = approval_scope._current()
    if (secret != "smtp_password" or scope is None or scope.conn is not conn
            or _plain_str(scope.identity.company_id) != target or target != company
            or not approval_scope.committing(scope.ctx)):
        raise Refusal(say("plugin_boundary_failed"), "forbidden")
    from .approvals import approver

    person = approver(scope.ctx)
    if person is None or _plain_str(person["id"]) != principal_id:
        raise Refusal(say("plugin_boundary_failed"), "forbidden")
    destination = check_manage_secrets(conn, principal_id, secret, target)
    _audit_change(conn, destination, "remove_secret")
    ok, _ = _store_operation(lambda: _platform_store().delete(destination.item))
    return ok


def read_secret(secret: str, target: str, *, consumer: str, prefer_smtp_environment: bool = False,
                _runner=None) -> str | None:
    """Consumer-only access, with no cache; saves/removals apply at the next read.

    Readers receive canonical destinations from committed engine settings, not
    user input. Company existence and permissions are checked by the mutation
    helpers against books. This accessor never opens books or creates a store.
    """
    secret = _plain_str(secret)
    target = _plain_str(target)
    consumer = _plain_str(consumer)
    item = _item(secret, target)
    app = approval_scope.running_app()
    if consumer != ("email" if secret == "smtp_password" else "assistant"):
        raise Refusal("This consumer may not read that secret.", "forbidden")
    if app is not None and (secret != "smtp_password"
                            or not approval_scope._executing_as("email", company_id=target)):
        raise Refusal("This consumer may not read that secret.", "forbidden")
    if secret == "smtp_password" and prefer_smtp_environment:
        configured = os.environ.get("ERPCLAW_SMTP_PASSWORD_" + target.replace("-", "_"))
        if configured is not None:
            return configured
    ok, value = _store_operation(lambda: _platform_store(runner=_runner).read(item))
    return value if ok and isinstance(value, str) else None


def read_smtp_password(company_id: str) -> str | None:
    """Read the saved password for the executing email company."""
    company = _email_company()
    if _plain_str(company_id) != company:
        raise Refusal("This consumer may not read that secret.", "forbidden")
    return read_secret("smtp_password", company, consumer="email")


def check_secret(engine, principal_id: str, secret: str, target: str, probe) -> dict:
    """Run a trusted TLS/auth-only probe; it must not send mail or log values.

    A model probe may make one minimal call. Its return is strictly boolean;
    remote replies and exception text can never become a response. A failure
    does not remove the saved value. This helper never writes to books.
    """
    _refuse_in_an_app()
    with engine.connect() as conn:
        destination = check_manage_secrets(conn, principal_id, secret, target)
        ok, value = _store_operation(lambda: _platform_store().read(destination.item))
        noun = "mail account's password" if secret == "smtp_password" else "model key"
        if not ok or not value:
            return {"works": False, "text": f"The {noun} is not set up."}
        ok, result = _store_operation(probe, value)
    works = ok and result is True
    failure = ("The mail account's password was refused. The saved password is kept."
               if secret == "smtp_password" else "The model key was refused. The saved key is kept.")
    return {"works": works, "text": "It works." if works else failure}


class _FileTime(ctypes.Structure):
    _fields_ = [("low", ctypes.c_uint32), ("high", ctypes.c_uint32)]


class _Credential(ctypes.Structure):
    _fields_ = [
        ("Flags", ctypes.c_uint32), ("Type", ctypes.c_uint32),
        ("TargetName", ctypes.c_wchar_p), ("Comment", ctypes.c_wchar_p),
        ("LastWritten", _FileTime), ("CredentialBlobSize", ctypes.c_uint32),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", ctypes.c_uint32), ("AttributeCount", ctypes.c_uint32),
        ("Attributes", ctypes.c_void_p), ("TargetAlias", ctypes.c_wchar_p),
        ("UserName", ctypes.c_wchar_p),
    ]


def _win_library():
    library = ctypes.WinDLL("Advapi32.dll", use_last_error=True)
    pointer = ctypes.POINTER(_Credential)
    for name, arguments, result in (
        ("CredWriteW", [pointer, ctypes.c_uint32], ctypes.c_int),
        ("CredReadW", [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                       ctypes.POINTER(pointer)], ctypes.c_int),
        ("CredDeleteW", [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32], ctypes.c_int),
        ("CredFree", [ctypes.c_void_p], None),
    ):
        function = getattr(library, name)
        function.argtypes, function.restype = arguments, result
    return library


class _WindowsStore:
    """Generic credentials, persisted for the current owner's account on this machine."""

    def read(self, item):
        library = _win_library()
        pointer = ctypes.POINTER(_Credential)()
        if not library.CredReadW(item, 1, 0, ctypes.byref(pointer)):
            if ctypes.get_last_error() == 1168:  # ERROR_NOT_FOUND
                return None
            raise _unavailable()
        try:
            return ctypes.string_at(pointer.contents.CredentialBlob,
                                    pointer.contents.CredentialBlobSize).decode("utf-8")
        finally:
            library.CredFree(pointer)

    def write(self, item, value):
        encoded = value.encode("utf-8")
        if len(encoded) > 2560:  # CRED_MAX_CREDENTIAL_BLOB_SIZE, measured in bytes
            raise Refusal("The value is too long for this operating system's credential store.",
                          "invalid_secret", field="value")
        blob = ctypes.create_string_buffer(encoded)
        credential = _Credential()
        credential.Type, credential.Persist = 1, 2  # GENERIC, LOCAL_MACHINE (same user only)
        credential.TargetName, credential.UserName = item, "ERPClaw"
        credential.CredentialBlobSize = len(encoded)
        credential.CredentialBlob = ctypes.cast(blob, ctypes.POINTER(ctypes.c_ubyte))
        try:
            if not _win_library().CredWriteW(ctypes.byref(credential), 0):
                raise _unavailable()
        finally:
            ctypes.memset(blob, 0, len(blob))

    def delete(self, item):
        if not _win_library().CredDeleteW(item, 1, 0) and ctypes.get_last_error() != 1168:
            raise _unavailable()


def _mac_libraries():
    security = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
    foundation = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    for name, arguments in (
        ("SecKeychainFindGenericPassword", [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
                                          ctypes.c_uint32, ctypes.c_void_p,
                                          ctypes.POINTER(ctypes.c_uint32),
                                          ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p)]),
        ("SecKeychainAddGenericPassword", [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
                                         ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
                                         ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]),
        ("SecKeychainItemModifyAttributesAndData", [ctypes.c_void_p, ctypes.c_void_p,
                                                   ctypes.c_uint32, ctypes.c_void_p]),
        ("SecKeychainItemDelete", [ctypes.c_void_p]),
    ):
        function = getattr(security, name)
        function.argtypes, function.restype = arguments, ctypes.c_int32
    foundation.CFRelease.argtypes, foundation.CFRelease.restype = [ctypes.c_void_p], None
    return security, foundation


class _MacStore:
    """Preserve the existing read command; write directly, never via process arguments."""

    def __init__(self, *, runner=None):
        self._runner = runner

    def read(self, item):
        result = (self._runner or subprocess.run)(
            ["security", "find-generic-password", "-s", item, "-w"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=20, check=False)
        return result.stdout.rstrip("\r\n") if result.returncode == 0 else None

    def _change(self, item, value=None):
        security, foundation = _mac_libraries()
        service = item.encode("utf-8")
        reference = ctypes.c_void_p()
        # Search by service, just as the existing reader does. Do not read the
        # old password during a replacement or a removal.
        status = security.SecKeychainFindGenericPassword(None, len(service), service, 0, None,
                                                         None, None, ctypes.byref(reference))
        if status not in (0, -25300):  # errSecItemNotFound
            raise _unavailable()
        try:
            if value is None:
                if status == 0 and security.SecKeychainItemDelete(reference) != 0:
                    raise _unavailable()
                return
            encoded = value.encode("utf-8")
            blob = ctypes.create_string_buffer(encoded)
            try:
                if status == 0:
                    status = security.SecKeychainItemModifyAttributesAndData(reference, None, len(encoded), blob)
                else:
                    status = security.SecKeychainAddGenericPassword(None, len(service), service, 0, b"",
                                                                   len(encoded), blob, None)
                if status != 0:
                    raise _unavailable()
            finally:
                ctypes.memset(blob, 0, len(blob))
        finally:
            if reference.value:
                foundation.CFRelease(reference)

    def write(self, item, value):
        self._change(item, value)

    def delete(self, item):
        self._change(item)


class _UnavailableStore:
    def read(self, item):
        return None

    def write(self, item, value):
        raise _unavailable()

    def delete(self, item):
        raise _unavailable()


def secrets_dir() -> Path:
    """The Linux file store's own folder, outside the data folder.

    $ERPCLAW_SECRETS_DIR, else $XDG_CONFIG_HOME/erpclaw/secrets, else
    ~/.config/erpclaw/secrets. A folder inside the data folder (or equal to it,
    or holding it) is refused: the store fails closed. Never logs a secret value.
    """
    raw = os.environ.get("ERPCLAW_SECRETS_DIR")
    if raw:
        base = Path(os.path.abspath(os.path.expanduser(raw)))
    else:
        xdg = os.environ.get("XDG_CONFIG_HOME")
        if xdg:
            base = Path(os.path.abspath(os.path.expanduser(xdg))) / "erpclaw" / "secrets"
        else:
            base = Path.home() / ".config" / "erpclaw" / "secrets"
    try:
        resolved = base.resolve(strict=False)
        data = data_root()
        if not data.is_absolute():
            data = Path.cwd() / data
        data_resolved = data.resolve(strict=False)
    except OSError:
        raise _unavailable()
    if (resolved == data_resolved or resolved.is_relative_to(data_resolved)
            or data_resolved.is_relative_to(resolved)):
        log.warning("secrets_dir_inside_data: the secrets folder must be outside the data folder; refusing")
        raise _unavailable()
    return base


def _linux_euid():
    try:
        return os.geteuid()
    except AttributeError:
        return None


class _LinuxStore:
    """One 0600 file per secret in its own 0700 folder outside the data folder.

    The folder and every file are owned by the server's user. A wrong mode, a
    wrong owner or a symbolic link refuses (fail closed) and nothing is read.
    Values are UTF-8 text; a value that cannot be decoded refuses. No operation
    ever logs a value.
    """

    def _path(self, item) -> Path:
        if (not isinstance(item, str) or not item or item.startswith(".") or "/" in item
                or "\\" in item or item in (".", "..")
                or not all(c.isalnum() or c in "-_." for c in item)):
            raise _unavailable()
        return secrets_dir() / item

    def _checked_dir(self, folder: Path, *, create: bool) -> bool:
        """True when the folder exists and is a sound 0700 dir of this user.

        False when it is missing and create is False (no store yet: nothing to
        read or delete). Otherwise the folder is made (create) or refused.
        """
        try:
            info = os.lstat(folder)
        except FileNotFoundError:
            if not create:
                return False
            try:
                folder.parent.mkdir(parents=True, exist_ok=True)
                try:
                    folder.mkdir(mode=0o700)
                except FileExistsError:
                    pass
                info = os.lstat(folder)
            except OSError:
                raise _unavailable()
        except OSError:
            raise _unavailable()
        if stat.S_ISLNK(info.st_mode):
            log.warning("secrets_dir_symlink: the secrets folder is a symbolic link; refusing")
            raise _unavailable()
        if not stat.S_ISDIR(info.st_mode):
            log.warning("secrets_dir_not_dir: the secrets path is not a folder; refusing")
            raise _unavailable()
        if stat.S_IMODE(info.st_mode) != 0o700:
            log.warning("secrets_dir_mode: the secrets folder is not mode 0700; refusing")
            raise _unavailable()
        euid = _linux_euid()
        if euid is not None and info.st_uid != euid:
            log.warning("secrets_dir_owner: the secrets folder is not owned by the server user; refusing")
            raise _unavailable()
        return True

    def _checked_file(self, path: Path) -> bool:
        """True when the file exists and is a sound 0600 regular file of this user.

        False when it is missing. A symlink, a wrong mode, a wrong owner or a
        non-regular file refuses (fail closed) and nothing is read.
        """
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return False
        except OSError:
            raise _unavailable()
        if stat.S_ISLNK(info.st_mode):
            log.warning("secrets_file_symlink: a secrets file is a symbolic link; refusing")
            raise _unavailable()
        if not stat.S_ISREG(info.st_mode):
            log.warning("secrets_file_not_regular: a secrets file is not a regular file; refusing")
            raise _unavailable()
        if stat.S_IMODE(info.st_mode) != 0o600:
            log.warning("secrets_file_mode: a secrets file is not mode 0600; refusing")
            raise _unavailable()
        euid = _linux_euid()
        if euid is not None and info.st_uid != euid:
            log.warning("secrets_file_owner: a secrets file is not owned by the server user; refusing")
            raise _unavailable()
        return True

    def read(self, item):
        path = self._path(item)
        if not self._checked_dir(path.parent, create=False):
            return None
        if not self._checked_file(path):
            return None
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        try:
            fd = os.open(path, flags)
        except OSError:
            raise _unavailable()
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
                raise _unavailable()
            euid = _linux_euid()
            if euid is not None and info.st_uid != euid:
                raise _unavailable()
            chunks = []
            while True:
                part = os.read(fd, 65536)
                if not part:
                    break
                chunks.append(part)
                if sum(len(c) for c in chunks) > 65536:
                    raise _unavailable()
        except OSError:
            raise _unavailable()
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            return b"".join(chunks).decode("utf-8")
        except (UnicodeError, ValueError):
            raise _unavailable()

    def write(self, item, value):
        if not isinstance(value, str):
            raise _unavailable()
        try:
            data = value.encode("utf-8")
        except UnicodeError:
            raise _unavailable()
        path = self._path(item)
        self._checked_dir(path.parent, create=True)
        self._checked_file(path)
        tmp = path.with_name(f".{path.name}.{random.token_hex(8)}.tmp")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        try:
            fd = os.open(tmp, flags, 0o600)
        except OSError:
            raise _unavailable()
        try:
            try:
                with os.fdopen(fd, "wb") as handle:
                    fd = None
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp, path)
                try:
                    dir_fd = os.open(path.parent, os.O_RDONLY)
                except OSError:
                    dir_fd = None
                if dir_fd is not None:
                    try:
                        os.fsync(dir_fd)
                    finally:
                        os.close(dir_fd)
            except OSError:
                raise _unavailable()
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            try:
                tmp.unlink()
            except OSError:
                pass

    def delete(self, item):
        path = self._path(item)
        if not self._checked_dir(path.parent, create=False):
            return
        if not self._checked_file(path):
            return
        try:
            path.unlink()
        except FileNotFoundError:
            return
        except OSError:
            raise _unavailable()


def _platform_store(*, runner=None):
    if sys.platform == "win32":
        return _WindowsStore()
    if sys.platform == "darwin":
        return _MacStore(runner=runner)
    if sys.platform == "linux" and os.environ.get("ERPCLAW_SECRETS_DIR"):
        # The file store is used only where its own folder is configured: the
        # books server sets ERPCLAW_SECRETS_DIR outside the data folder. Without
        # it Linux has no store, and the mail binding keeps the old files.
        return _LinuxStore()
    # Secret Service support requires a later reviewed desktop integration.
    return _UnavailableStore()


_BINDING_PREFIX = "erpclaw-v3-smtp-binding-"
_BINDING_KEY_ITEM = _BINDING_PREFIX + "key"


def _binding_item(item: str, bound_company: str) -> str:
    name = _plain_str(item)
    company = _email_company()
    if name is None or not name.startswith(_BINDING_PREFIX):
        raise ValueError("The store item must be an SMTP binding.")
    if company != bound_company or name not in (_BINDING_PREFIX + company, _BINDING_KEY_ITEM):
        raise Refusal(say("plugin_boundary_failed"), "forbidden")
    return name


@dataclass(frozen=True, slots=True)
class _BindingStore:
    _company: str

    def read(self, item: str) -> str | None:
        return _platform_store().read(_binding_item(item, self._company))

    def write(self, item: str, value: str) -> None:
        _platform_store().write(_binding_item(item, self._company), value)

    def delete(self, item: str) -> None:
        name = _binding_item(item, self._company)
        if name == _BINDING_KEY_ITEM:
            raise Refusal(say("plugin_boundary_failed"), "forbidden")
        _platform_store().delete(name)


def binding_store() -> _BindingStore | None:
    """A handle for the executing email company, or None on a platform without a store.

    The Linux backend checks the configured directory when an item is accessed.
    """
    company = _email_company()
    store = _platform_store()
    return None if isinstance(store, _UnavailableStore) or store is None else _BindingStore(company)


def _sender_binding_store():
    """The store the mail sender keeps its binding records in, or None without one.

    Inside any app callback this is the company-checked handle of binding_store().
    Code outside every app callback is the engine's own, as for read_secret.
    """
    if approval_scope.running_app() is not None:
        return binding_store()
    store = _platform_store()
    return None if isinstance(store, _UnavailableStore) else store

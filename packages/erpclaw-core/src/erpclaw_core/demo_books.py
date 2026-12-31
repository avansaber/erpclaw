"""Demo books: books made as demo books, the only books where an app that is not signed runs.

Such an app's code reaches all that its process reaches, so before it runs ERPClaw looks at the other
databases of the same database server. It refuses when one of them holds books that were not made as demo
books, or when it cannot tell. It reads only, opens one connection for each database, and keeps nothing.
A database whose name ends in `_test` is passed over (test runs drop all in it), and so is a database this
login may not open. It does not see a second database server or books in a file.

Owner command only, no card: `erpclaw-demo-books create` makes demo books in an empty PostgreSQL database,
and `erpclaw-demo-books add WHEEL` adds an app that is not signed to them, switched off. `add` reads the app
file only after it knows that the books were made as demo books and that no other books are beside them; the
app's code runs only in child processes, never in this one.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from pathlib import Path

OWNER_ONLY = True  # the runtime-policy scanner skips this module (tests/test_runtime_role.py)

NEIGHBOUR_WORDS = ("The database {name} on this database server holds books that are not demo books, or ERPClaw "
                   "cannot look into it. An app that is not signed does not run on the same server. Put the demo "
                   "books on a database server of their own.")
# The same refusal when the books are found on another database server, that a second address of this process points
# to: the words name the setting that holds that address (never its value), as the first may be alone on its own.
SECOND_ADDRESS_WORDS = ("The database {name} on the database server that {settings} {points} to holds books that "
                        "are not demo books, or ERPClaw cannot look into it. An app that is not signed does not run "
                        "while {settings} {points} there. Load the settings of the demo books again.")
PICKS_WORDS = ("The books address picks its database with service, dbname or database. Name the database in the "
               "address itself.")
UNSEEN_WORDS = ("ERPClaw cannot see the other databases on this database server, so an app that is not signed "
                "does not run.")
# Each books address a process may hold. The owner login can see books that are closed to the runtime login.
ADDRESS_NAMES = ("ERPCLAW_DATABASE_URL", "ERPCLAW_MIGRATION_URL", "ERPCLAW_OWNER_DATABASE_URL")
# Query keys that would send each connection to one database whatever database the address names.
_PICKS_DATABASE = {"dbname", "database", "service"}


class NeighbourRefused(RuntimeError):
    """Another database on the server holds books that are not demo books, or cannot be looked at."""


# The own database of an address that leaves out nothing: no database has an empty name.
NOTHING_LEFT_OUT = ""


def process_addresses() -> list[tuple[str, str | None]]:
    """Each books address of this process, from its environment. Only the database of the first, the books
    the loader read, is left out (None: the one it opens); the database that a second or third address
    names is looked at like any other one, so books that are not demo books there refuse too."""
    from .db import database_url

    try:
        first = os.environ.get("ERPCLAW_DATABASE_URL") or database_url()
    except Exception:  # noqa: BLE001 (no address: nothing can be looked at, and the check refuses)
        return []
    found = [first]
    for name in ADDRESS_NAMES[1:]:
        value = os.environ.get(name)
        if value and value not in found:
            found.append(value)
    return [(found[0], None)] + [(address, NOTHING_LEFT_OUT) for address in found[1:]]


def refuse_beside_real_books(addresses: Iterable[tuple[str, str | None]]) -> None:
    """Refuse, naming the database, when another database on the server of any of `addresses` holds books
    that were not made as demo books or cannot be read; refuse when the databases cannot be listed. Each
    address is (url, own database): the own database is left out, the one the url opens when it is None,
    and none when it is empty."""
    addresses = list(addresses)
    if not addresses:
        raise NeighbourRefused(UNSEEN_WORDS)
    first = _server_of(addresses[0][0])
    for url, own in addresses:
        _check_server(url, own, _settings_of(url) if _server_of(url) != first else [])


def _server_of(url: str) -> tuple | None:
    """The database server an address points to: its host and port (5432 when it names none), or None when the
    address cannot be read."""
    from sqlalchemy.engine import make_url

    try:
        address = make_url(url)
    except Exception:  # noqa: BLE001 (an address that cannot be read refuses in the look itself)
        return None
    return (address.host or address.query.get("host"), address.port or 5432)


def _settings_of(url: str) -> list[str]:
    """The names of the settings of this process that hold this address, in their fixed order."""
    return [name for name in ADDRESS_NAMES if os.environ.get(name) == url]


def _neighbour_words(name: str, settings: list[str]) -> str:
    if not settings:
        return NEIGHBOUR_WORDS.format(name=name)
    return SECOND_ADDRESS_WORDS.format(name=name, settings=" and ".join(settings),
                                       points="points" if len(settings) == 1 else "point")


def _check_server(url: str, own: str | None, settings: list[str]) -> None:
    """Refuse when a database beside `own` on the server of `url` holds books that are not demo books. `settings`
    name the settings that hold an address of another server than the first address, for the words; else empty."""
    from sqlalchemy.engine import make_url

    from .db import require_postgresql

    try:
        address = make_url(require_postgresql(url))
    except Exception:  # noqa: BLE001 (no address that can be read: it cannot tell, so it refuses)
        raise NeighbourRefused(UNSEEN_WORDS) from None
    if {key.lower() for key in address.query} & _PICKS_DATABASE:
        raise NeighbourRefused(PICKS_WORDS)
    try:
        if own is not None and not address.database:  # a server address, as a restore's target names it
            address = address.set(database="postgres")
        names = _neighbours(address, own)
    except Exception:  # noqa: BLE001 (the databases cannot be listed: it cannot tell, so it refuses)
        raise NeighbourRefused(UNSEEN_WORDS) from None
    for name in names:
        try:
            demo = _holds_only_demo_books(address.set(database=name))
        except Exception:  # noqa: BLE001 (the database cannot be read: it cannot tell, so it refuses)
            demo = False
        if not demo:
            raise NeighbourRefused(_neighbour_words(name, settings))


def _reading(address):
    from sqlalchemy import create_engine, event
    from sqlalchemy.pool import NullPool

    from .db import _postgres_begin

    engine = create_engine(address, future=True, hide_parameters=True, poolclass=NullPool)
    event.listen(engine, "begin", _postgres_begin)
    return engine


def _neighbours(address, own: str | None) -> list[str]:
    """The other databases of the server that take connections and that this login may open, but those whose
    name ends in `_test`."""
    from .db import read_only

    engine = _reading(address)
    try:
        with read_only(engine) as conn:
            if own is None:
                own = conn.exec_driver_sql("SELECT current_database()").scalar_one()
            names = conn.exec_driver_sql(
                "SELECT datname FROM pg_database WHERE datallowconn "
                "AND has_database_privilege(datname, 'CONNECT') ORDER BY datname").scalars().all()
    finally:
        engine.dispose()
    return [name for name in names if name != own and not name.endswith("_test")]


def _holds_only_demo_books(address) -> bool:
    """Whether a database holds no books, or one set made as demo books. A table named `erpclaw_books` in
    any schema means books."""
    from .db import OWNER_TABLE, demo_from_birth, read_only

    engine = _reading(address)
    try:
        with read_only(engine) as conn:
            found = conn.exec_driver_sql("SELECT count(*) FROM pg_class WHERE relname = %(name)s",
                                         {"name": OWNER_TABLE}).scalar_one()
            if found == 0:
                return True
            return found == 1 and demo_from_birth(conn)
    finally:
        engine.dispose()



# --- the owner command -------------------------------------------------------

USAGE = """usage: erpclaw-demo-books create | add WHEEL | --help

create     Make demo books in an empty PostgreSQL database: ERPCLAW_MIGRATION_URL names it with the
           owner login, ERPCLAW_DATABASE_URL with the runtime login. They stay demo books for ever.
add WHEEL  Add an app of your own, not signed, to these demo books, switched off: the app file is
           checked, its approval is recorded with no signature, its files go into the folder that
           ERPCLAW_APPROVED_APPS names, and the owner update adds it to the books.
Neither runs beside books that are not demo books on the same database server."""

MADE_WORDS = "Demo books made. They stay demo books for ever. Never put real business data in them."
NOT_EMPTY_WORDS = "This database is not empty. Demo books need an empty database. Nothing was changed."
NOT_DEMO_WORDS = ("These books were not made as demo books. An app that is not signed runs only in demo books. "
                  "Nothing was changed.")
NO_FOLDER_WORDS = "ERPCLAW_APPROVED_APPS names no folder for the app. Nothing was changed."
OLDER_WORDS = "These books hold {title} {version}, and an older version cannot replace it. Nothing was changed."
MIGRATION_WORDS = ("The migration file {file} already ran in these books and is not the same any more. Put the "
                   "change in a new migration file, or start again with empty demo books. Nothing was changed.")
ADDED_WORDS = ("{title} {version} is in these demo books, switched off. It is not signed and nobody reviewed it. "
               "Start the books server and switch it on in the chat.")
AGAIN_WORDS = ("{title} {version} is in these demo books with its new files. It is not signed and nobody "
               "reviewed it. Start the books server again.")
WARNING_WORDS = ("Do not add an app that you did not write or did not read: its code can read all that your "
                 "computer user can read.")
MAKE_FIRST_WORDS = "Make demo books first with erpclaw-demo-books create, in an empty database."
APPROVAL_KEPT_WORDS = ("The approval of the new files of {title} {version} stays in these books, but those files "
                       "are not in them.")
UNREADABLE_WORDS = "These books cannot be read. The reason: {reason}"
UNRECORDED_WORDS = "The app cannot be recorded in these books. The reason: {reason}"
NO_OLD_FOLDER_WORDS = ("The folder of {title} {version}, which these books hold, is not in the apps folder, so its "
                       "migration files cannot be compared. Start again with empty demo books.")
MOVED_OLD_FOLDER_WORDS = ("The folder of {title} {version}, which these books hold, is not in the apps folder, so its "
                          "migration files cannot be compared. An earlier add that did not end moved it to "
                          "{folder}: move it back to {target}, or start again with empty demo books.")
NOT_ADDED_WORDS = "The owner update did not add {title} {version}."
OLD_FOLDER_KEPT_WORDS = "The old folder of the app is kept at {folder}."
UNWRITTEN_WORDS = "The approved app folder cannot be written."
BUSY_WORDS = ("Another erpclaw-demo-books add is at work in this apps folder. Run this command again when it has "
              "ended. Nothing was changed.")
UPDATED_UNREAD_WORDS = "The owner update ran, but ERPClaw cannot tell if {title} {version} is in these books now."
CHECK_AGAIN_WORDS = "Check that the database server runs, then run this command again."
# The folder an app folder is moved to while `add` runs, beside the apps folder: the prefix, then
# "<distribution>-<version>-" and a random part.
OLD_PREFIX = ".erpclaw-demo-old-"


class _Refused(Exception):
    """A refusal of the command. `lines` are shown as they are; one line of ours ends in "Nothing was changed."
    unless `as_is` (the owner update's own words)."""

    def __init__(self, *lines: str, as_is: bool = False):
        super().__init__(*lines)
        self.lines = [line for line in lines if line]
        self.as_is = as_is


def _owner_addresses(owner_address: str) -> list[tuple[str, str | None]]:
    """The addresses to look with. Only the database of the owner login's address is left out: the one the
    command has just proved (empty, or made as demo books). Every other books address of this process is looked
    at with nothing left out, its own database too."""
    return [(owner_address, None)] + [(address, NOTHING_LEFT_OUT) for address, _own in process_addresses()
                                      if address != owner_address]


def _first_steps() -> tuple[str, str]:
    """What both words check first: the build and the books' kind, then the owner address and the runtime
    role, read as `erpclaw-books-create` reads them."""
    from . import admission, db

    refusal = admission.outside_apps_refusal()
    if refusal is not None:
        raise _Refused(refusal)
    try:
        return db.migration_url(), db.runtime_role()
    except Exception as exc:  # noqa: BLE001 (a missing or wrong address has fixed words of its own)
        raise _Refused(str(exc) or "The books cannot be found.") from None


def _read(owner_address: str, question):
    """One answer from the books, on a read-only connection of the owner login."""
    from . import admission
    from .db import read_only

    engine = _reading(owner_address)
    try:
        with read_only(engine) as conn:
            return question(conn)
    except Exception as exc:  # noqa: BLE001 (the driver's words can hold the address: only its kind is shown)
        raise _Refused(UNREADABLE_WORDS.format(reason=admission._books_reason(exc))) from None
    finally:
        engine.dispose()


def _look_beside(owner_address: str) -> None:
    try:
        refuse_beside_real_books(_owner_addresses(owner_address))
    except NeighbourRefused as exc:
        raise _Refused(str(exc)) from None


def _holds_a_table(conn) -> bool:
    """Whether the database holds a table or a materialized view in any schema that is not one of the
    system's, as the look beside the books reads `pg_class` in every schema."""
    return bool(conn.exec_driver_sql(
        "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE c.relkind IN ('r', 'p', 'f', 'm') AND n.nspname NOT IN ('pg_catalog', 'information_schema') "
        "AND left(n.nspname, 8) NOT IN ('pg_toast', 'pg_temp_')").scalar_one())


def create() -> list[str]:
    """Demo books in the empty database of the owner address, made in one transaction."""
    from .db import make_engine
    from .setup import create_own_books

    owner_address, role = _first_steps()
    if _read(owner_address, _holds_a_table):
        raise _Refused(NOT_EMPTY_WORDS)
    _look_beside(owner_address)
    engine = None
    try:
        engine = make_engine(owner_address, create=True)
        create_own_books(engine, runtime_role=role, demo=True)
    except Exception as exc:  # noqa: BLE001 (one transaction: a failure leaves the database as it was)
        raise _Refused(str(exc) or "The books cannot be made.") from None
    finally:
        if engine is not None:
            engine.dispose()
    return [MADE_WORDS]


def _recorded(conn, name: str) -> dict | None:
    """The install record these books hold for the app, or None."""
    from sqlalchemy import inspect, select

    from . import models as m

    if not inspect(conn).has_table(m.plugin_install.name):
        return None
    row = conn.execute(select(m.plugin_install).where(m.plugin_install.c.name == name)).mappings().first()
    return dict(row) if row is not None else None


def _held_folder(root: Path, approvals, name: str, version: str) -> Path | None:
    """The approved folder of the version these books record for the app, when it is there."""
    from packaging.version import InvalidVersion, Version

    for approval in approvals:
        try:
            same = approval.name == name and Version(approval.version) == Version(version)
        except InvalidVersion:
            same = False
        if same and (root / approval.distribution / approval.version).is_dir():
            return root / approval.distribution / approval.version
    return None


def _changed_migration(folder: Path, files: Mapping[str, bytes]) -> str | None:
    """The first migration file of an approved folder that the wheel holds with other content, or not at all."""
    for path in sorted(folder.glob("*/migrations/versions/*.py")):
        if files.get(path.relative_to(folder).as_posix()) != path.read_bytes():
            return path.name
    return None


def _same_files(folder: Path, digest: str) -> bool:
    """Whether an approved folder holds exactly these files and no signing statement."""
    from . import admission

    if not folder.is_dir() or any((folder / name).exists() for name in admission._STATEMENT_FILES):
        return False
    try:
        return admission.files_digest(folder) == digest
    except admission.AdmissionRefused:
        return False


@contextmanager
def _one_add(root: Path):
    """The lock of the apps folder, held to the end of an `add`: a second one at the same time refuses. It is
    taken on the folder that holds the apps folder (which is there, while the apps folder may not be yet),
    so it makes nothing: no folder and no file. The system lets it go when the process ends, also when it is
    killed."""
    import fcntl

    try:
        fd = os.open(root.parent, os.O_RDONLY)
    except OSError:
        raise _Refused(UNWRITTEN_WORDS) from None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise _Refused(BUSY_WORDS) from None
        yield
    finally:
        os.close(fd)


def _moved_out(root: Path, distribution: str, version: str) -> Path | None:
    """A folder of this version that an earlier add moved out and did not bring back, when there is one."""
    found = sorted(root.parent.glob(f"{OLD_PREFIX}{distribution}-{version}-*/app"))
    return next((path for path in found if path.is_dir()), None)


def _move_out(folder: Path, root: Path, distribution: str, version: str) -> Path | None:
    """Move the approved folder of this version, which holds other files, out of the apps folder; returns the
    folder that holds it now, or None when there was none."""
    if not folder.exists():
        return None
    holder = Path(tempfile.mkdtemp(prefix=f"{OLD_PREFIX}{distribution}-{version}-", dir=root.parent))
    try:
        folder.rename(holder / "app")
    except OSError:
        holder.rmdir()
        raise
    return holder


def _put_back(folder: Path, made: bool, holder: Path | None, new_folders: list[Path]) -> list[str]:
    """After a failed add: the new folder away, the old one back, and the folders this add made for it away
    when they are empty. Returns words when the old one stays out."""
    if made:
        shutil.rmtree(folder, ignore_errors=True)
    words = []
    if holder is not None:
        try:
            (holder / "app").rename(folder)
            holder.rmdir()
        except OSError:
            words.append(OLD_FOLDER_KEPT_WORDS.format(folder=holder / "app"))
    for made_folder in reversed(new_folders):
        try:
            made_folder.rmdir()
        except OSError:
            pass
    return words


def _without_unchanged(line: str) -> str:
    """A line with no closing "Nothing was changed.", for when something stays changed."""
    return line.removesuffix("Nothing was changed.").rstrip()


def _approve(owner_address: str, inspected, manifest_digest: str) -> dict | None:
    """The approval row of these exact files with no signature, written by the owner login, unless it is
    there. The runtime login writes none. Returns the row it wrote, or None when the row was there."""
    from sqlalchemy import select

    from . import models as m
    from .common import now
    from .db import make_engine
    from .principals import OWNER

    row = dict(distribution=inspected.distribution, name=inspected.name, version=inspected.version,
               manifest_digest=manifest_digest, files_digest=inspected.files_digest, signature_id="")
    engine = make_engine(owner_address)
    try:
        with engine.begin() as conn:
            held = conn.execute(select(m.app_approval.c.name).where(
                *(m.app_approval.c[key] == value for key, value in row.items()))).first()
            if held is not None:
                return None
            row.update(approver=OWNER, approved_at=now(), card_key=str(uuid.uuid4()))
            conn.execute(m.app_approval.insert().values(**row))
            return row
    finally:
        engine.dispose()


def _disapprove(owner_address: str, row: dict) -> bool:
    """Take away the one approval row that this add wrote, by the owner login; whether it is gone."""
    from . import models as m
    from .db import make_engine

    try:
        engine = make_engine(owner_address)
    except Exception:  # noqa: BLE001 (the row stays, and the words say so)
        return False
    try:
        with engine.begin() as conn:
            conn.execute(m.app_approval.delete().where(*(m.app_approval.c[key] == value
                                                         for key, value in row.items())))
        return True
    except Exception:  # noqa: BLE001 (the row stays, and the words say so)
        return False
    finally:
        engine.dispose()


def _update(owner_address: str) -> tuple[int, list[str]]:
    """The owner update in a second process, as `erpclaw-books-update` runs: this process never imports the
    app. It gets no ERPCLAW_OWNER_DATABASE_URL but the owner address that was proved. Returns its exit code and
    the lines of its standard error, each fit to show."""
    from .books_update import _sanitize

    env = dict(os.environ)
    if env.get("ERPCLAW_OWNER_DATABASE_URL") != owner_address:
        env.pop("ERPCLAW_OWNER_DATABASE_URL", None)
    proc = subprocess.run([sys.executable, "-I", "-m", "erpclaw_core.books_update"], stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, env=env)
    return proc.returncode, [line for line in (_sanitize(raw) for raw in proc.stderr.splitlines()) if line]


def add(wheel_path: Path) -> list[str]:
    """Add an app that is not signed to these demo books, switched off; returns the lines to show.

    The order is the safety. First the build and the books' kind and the apps folder, then that the books
    were made as demo books, then the other databases of the server, all before the app file is read. Its
    manifest is read in a child process. Nothing is written before the migration files that already ran are
    compared. Steps 6 to 8 hold the lock of the apps folder. The owner update runs in a second process; when it
    fails, the new folder goes and the old one comes back."""
    from . import admission, plugin_switch
    from .db import demo_from_birth

    owner_address, _role = _first_steps()
    root = admission.approved_root()
    # The apps folder may not be there yet (step 7 makes it), but the folder that holds it must be: the lock
    # of steps 6 to 8 is taken on it, and an old app folder is moved out into it.
    root = root.absolute() if root is not None else None
    if root is None or (root.exists() and not root.is_dir()) or not root.parent.is_dir():
        raise _Refused(NO_FOLDER_WORDS)
    if not _read(owner_address, demo_from_birth):
        raise _Refused(NOT_DEMO_WORDS, MAKE_FIRST_WORDS)
    _look_beside(owner_address)

    try:
        inspected = admission.check_unsigned_wheel(wheel_path)
        staging = admission._stage_wheel(inspected, approved_apps=root, staging_root=None)
    except admission.AdmissionRefused as exc:
        raise _Refused(str(exc)) from None
    try:
        record = admission.AdmissionRecord(inspected.distribution, inspected.name, inspected.version,
                                           inspected.files_digest, None, "")
        card = admission.check_manifest(staging, record)
    except admission.AdmissionRefused as exc:
        raise _Refused(str(exc)) from None
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    title = card.get("title") or inspected.name

    with _one_add(root):
        recorded = _record_new_files(owner_address, root, inspected, card, title)

    connects = plugin_switch._adds_connections(card, recorded)
    return [f"Adds: {card['adds'] or 'Nothing.'}",
            f"Connects to: {', '.join(connects) or 'Nothing outside this computer.'}",
            (ADDED_WORDS if recorded is None else AGAIN_WORDS).format(title=title, version=inspected.version)]


def _record_new_files(owner_address: str, root: Path, inspected, card: dict, title: str) -> dict | None:
    """Steps 6 to 8 of `add`, under the lock of the apps folder: compare, write, update. Returns the install
    record the books held before."""
    from packaging.version import Version

    from . import admission

    recorded, approvals = _read(owner_address, lambda conn: (_recorded(conn, inspected.name),
                                                             admission.read_approvals(conn)))
    if recorded is not None:
        if Version(inspected.version) < Version(recorded["version"]):
            raise _Refused(OLDER_WORDS.format(title=title, version=recorded["version"]))
        held = _held_folder(root, approvals, inspected.name, recorded["version"])
        if held is None:
            target = root / inspected.distribution / recorded["version"]
            moved = _moved_out(root, inspected.distribution, recorded["version"])
            if moved is not None:
                raise _Refused(MOVED_OLD_FOLDER_WORDS.format(title=title, version=recorded["version"],
                                                             folder=moved, target=target))
            raise _Refused(NO_OLD_FOLDER_WORDS.format(title=title, version=recorded["version"]))
        changed = _changed_migration(held, inspected.files)
        if changed is not None:
            raise _Refused(MIGRATION_WORDS.format(file=changed))

    folder = root / inspected.distribution / inspected.version
    same = _same_files(folder, inspected.files_digest)
    holder, made, approved = None, False, None
    new_folders = [path for path in (root, root / inspected.distribution) if not path.exists()]

    def back() -> list[str]:
        """All that this add wrote, taken back; the words of what stays, when something does."""
        kept = _put_back(folder, made, holder, new_folders)
        if approved is not None and not _disapprove(owner_address, approved):
            kept.append(APPROVAL_KEPT_WORDS.format(title=title, version=inspected.version))
        return kept

    def refused(*lines: str, as_is: bool = False) -> _Refused:
        """The refusal after a write: its words, and when something stays changed, what stays, with no line
        that says nothing was changed."""
        from .books_create import _sanitize

        kept = back()
        if kept:  # each line fit to show, as `_fail` makes ours, but with no closing "Nothing was changed."
            return _Refused(*(_without_unchanged(_sanitize(line)) for line in lines), *kept, as_is=True)
        return _Refused(*lines, as_is=as_is)

    try:
        if not same:
            root.mkdir(exist_ok=True)
            holder = _move_out(folder, root, inspected.distribution, inspected.version)
        admission.unpack_approved(inspected, b"", b"", approved_apps=root)
        made = not same
        approved = _approve(owner_address, inspected, card["manifest_digest"])
        code, words = _update(owner_address)
    except admission.AdmissionRefused as exc:
        raise refused(str(exc)) from None
    except OSError:
        raise refused(UNWRITTEN_WORDS) from None
    except _Refused as exc:
        raise refused(*exc.lines) from None
    except Exception as exc:  # noqa: BLE001 (the driver's words can hold the address: only its kind is shown)
        raise refused(UNRECORDED_WORDS.format(reason=admission._books_reason(exc))) from None
    except BaseException:
        back()
        raise
    if code != 0:  # the update is one transaction: it changed nothing, and back() takes away the rest
        raise refused(*words, as_is=True)
    try:
        after = _read(owner_address, lambda conn: _recorded(conn, inspected.name))
    except _Refused as exc:  # the update ran and changed the books: the new folder stays, the old one is named
        kept = OLD_FOLDER_KEPT_WORDS.format(folder=holder / "app") if holder is not None else ""
        raise _Refused(UPDATED_UNREAD_WORDS.format(title=title, version=inspected.version), *exc.lines,
                       CHECK_AGAIN_WORDS, kept, as_is=True) from None
    if after is None or after["artifact_digest"] != inspected.files_digest:
        words.append(NOT_ADDED_WORDS.format(title=title, version=inspected.version))
        raise refused(*words, as_is=True)
    if holder is not None:
        shutil.rmtree(holder, ignore_errors=True)
    return recorded


def _shown(exc: _Refused) -> list[str]:
    """The lines of a refusal: ours sanitized and ending in the books-unchanged sentence, the update's as they
    are (it sanitized them)."""
    from .books_create import _fail

    if exc.as_is:
        return exc.lines
    first, *rest = exc.lines or [""]
    return [_fail(first), *rest]


def main(argv: list[str] | None = None) -> int:
    """`create`, `add WHEEL`, or `--help` for the usage."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ["--help"]:
        print(USAGE)
        return 0
    if args == ["create"]:
        run, last = create, []
    elif len(args) == 2 and args[0] == "add" and args[1] and not args[1].startswith("-"):
        run, last = (lambda: add(Path(args[1]))), [WARNING_WORDS]
    else:
        print(USAGE, file=sys.stderr)
        return 1
    try:
        lines = run()
    except _Refused as exc:
        for line in _shown(exc) + last:
            print(line, file=sys.stderr)
        return 1
    for line in lines + last:
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

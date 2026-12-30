"""Restore at the backup's recorded revision, prove, then migrate.

The engine's restore (`backup.restore`) takes only a backup of this program's own core revision and plugin
artifacts. This route takes a backup of an older schema as well, without changing that path:

1. read the backup and check its files against the manifest; accept it only when its format is one this program
   reads, its core revision and every plugin revision it records are in this installation's chains, and every plugin
   it records is installed here (a newer schema, a plugin this installation lacks, or a revision outside the chain is
   refused with a plain sentence, before anything is created). Populated books from before ledger format 2 are
   refused as well; only an uninitialised, empty schema can cross that boundary;
2. stage a new database privately (`backup._PostgresStage`: a random name, admission closed and checked),
   create its schema at the backup's recorded core and plugin revisions (Alembic upgrade to those revisions),
   load the rows by the backup's own column lists, against the schema the catalog then shows (never the running
   code's tables), and commit;
3. prove, in a new transaction, that every table dumps exactly as the backup holds it at that revision (the book
   diff, each row's columns in the backup's own order);
4. in one transaction, run the migrations to this installation's head (core, then each plugin branch the books hold),
   initialise the ownership mark and identity for an empty pre-format-2 schema, end every open session and void
   every unused sign-in code, refresh each plugin's install record to the installed
   version and digests (as an update's first start does), run
   the integrity checks (`backup._integrity`, the install check), apply the runtime role's grants, and commit;
5. only then publish the database under its final name, without replacing anything, and return it. Switching to it
   (the books pointer) is the service's step, not this module's.

A failure at any step before publication removes what this call staged and publishes nothing. Called by the service
with the owner's database authority, never by the engine; it takes no engine and reads no books URL.
"""
from __future__ import annotations

import json
import logging
import secrets
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version
from sqlalchemy import create_engine, func, select, text, update
from sqlalchemy.engine import Connection, Engine, make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool, StaticPool

from . import files as files_mod
from .backup import (FORMAT, SQLITE_RESTORE_MESSAGE, VERSION_TABLE, BackupRefused, NewPostgresDatabase, NewSqliteFile,
                     _backup_approvals, _decode, _digest, _dump, _integrity, _PostgresStage, _matches_restored_consent, _q,
                     _refuse_left_out, _require_identity, _require_mark, _rows, _sha, _versions, currency_rows_differ_by_book,
                     drop_trial_role, trial_role)
from .db import demo_from_birth, metadata
from .backup_reflect import Reflected, Revisions, chains, classify, dump, key_order, reflect, restore_order
from .migrate import applied_revisions, upgrade, upgrade_plugin
from .restore_rows import check_account_roles, restore_account_roles, restore_currency_rows

# _PostgresStage requires CREATEDB and opens the new database with target.server_url's owner credential.
# Its schema creation, proof and migrations all use that connection; the runtime role only receives grants.
OWNER_ONLY = True  # existing runtime-policy scanner convention for owner/maintenance commands
log = logging.getLogger(__name__)

NEWER = "This backup was made by a newer ERPClaw; update ERPClaw first."
BEFORE_FORMAT_2 = ("This backup uses an older bookkeeping format and cannot be upgraded by this ERPClaw. "
                   "Your current books have not been changed.")
PG_TRIAL_NAME = "erpclaw_trial_"  # the final name a trial's copy would have; nothing is published under it
_HOOK = None  # tests only: called with a step name, to fail between the steps


# The hosted-model consent, by its table, its actions and its subject: a migration's audit row that names any of these
# changed the consent, and the restore refuses it, as for any other change of the consent.
_CONSENT_MARKS = ("hosted_books_consent", "hosted_consent", "consent_hosted")


def _applied_revisions(recorded: Revisions, migrated: Revisions) -> set[str]:
    """Every revision this restore applied, as it read them: on core's chain and on each plugin branch the books hold,
    the revisions newer than the backup's recorded one, up to the head it reached; on a branch the backup did not hold
    (installed by the restore), all of its revisions."""
    core_chain, plugin_chains = chains()

    def newer(chain: list[str], since: str | None) -> set[str]:  # chains are newest first
        return set(chain[:chain.index(since)]) if since in chain else set(chain)

    applied = newer(core_chain, recorded.core)
    for name in migrated.plugins:
        chain = plugin_chains.get(name, [])
        applied |= newer(chain, recorded.plugins[name]) if name in recorded.plugins else set(chain)
    return applied


def _upgraded_audit(backup_lines: list[str], migrated_lines: list[str], applied: set[str]) -> list[str]:
    """The audit log after the migrations: every row of the backup kept, and only rows that a migration this restore
    applied wrote as the upgrade: actor 'upgrade', its detail naming the revision that wrote it (one of `applied`),
    and nothing about the hosted-model consent. Any other change refuses the restore."""
    from collections import Counter

    backup, migrated = Counter(backup_lines), Counter(migrated_lines)
    if backup - migrated:
        raise BackupRefused("the upgrade removed or changed a row of the backup's audit log")
    for line in (migrated - backup).elements():
        row = json.loads(line)
        if row.get("actor") != "upgrade":
            raise BackupRefused("the upgrade added an audit row that no migration wrote")
        try:
            detail = json.loads(row.get("detail") or "null")
        except ValueError:
            detail = None
        said = " ".join(str(v) for v in (row.get("action"), row.get("document_type"), row.get("document_id"),
                                        row.get("detail"))).lower()
        if any(mark in said for mark in _CONSENT_MARKS):
            raise BackupRefused("a migration wrote an audit row about the hosted-model consent; "
                                "a restore cannot keep a consent that a migration changed")
        if not isinstance(detail, dict) or detail.get("revision") not in applied:
            raise BackupRefused("the upgrade added an audit row that names no revision this restore applied")
    return migrated_lines


def _hook(step: str, **kw) -> None:
    if _HOOK is not None:
        _HOOK(step, **kw)


@dataclass(frozen=True)
class UpgradedRestore:
    location: str  # the new database's name, published; the service switches to it
    digest: str  # the backup's manifest digest
    recorded: Revisions  # the revisions the backup recorded, at which it was restored and proven
    migrated: Revisions  # the revisions the published books are at


@dataclass(frozen=True)
class TrialResult:
    digest: str  # the backup's manifest digest
    recorded: Revisions  # the revisions the backup recorded, at which the copy was proven
    migrated: Revisions  # the revisions the copy reached: this installation's head, candidate included
    installs: dict[str, str]  # each app's install record status on the migrated copy
    candidate: str  # the app that was tried
    candidate_files_digest: str  # the files digest of the exact app that was tried


# --- reading and accepting the backup ------------------------------------------------------------------------------

def _format(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def read(path: Path) -> tuple[dict, dict[str, list[str]]]:
    """The manifest and every table file, each checked against the manifest's rows and sha256."""
    try:
        manifest = json.loads((path / "MANIFEST.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise BackupRefused("The backup has no readable manifest.") from None
    if not isinstance(manifest, dict) or not isinstance(manifest.get("tables"), dict):
        raise BackupRefused("the backup's manifest is not one ERPClaw writes")
    for key in ("format", "format_version"):
        if key == "format_version" and key not in manifest:
            continue  # the engine's own export writes `format` alone
        found = _format(manifest.get(key))
        if found is not None and found > FORMAT:
            raise BackupRefused(NEWER)
        if found != FORMAT:
            raise BackupRefused(f"the backup's format {manifest.get(key)!r} is not one this ERPClaw reads")
    files: dict[str, list[str]] = {}
    for name, meta in manifest["tables"].items():
        if not (isinstance(name, str) and name.replace("_", "").isalnum() and name.isascii()):
            raise BackupRefused("the backup's manifest names a table ERPClaw would not make")
        if (not isinstance(meta, dict) or type(meta.get("rows")) is not int or meta["rows"] < 0
                or not isinstance(meta.get("sha256"), str)):
            raise BackupRefused(f"the backup's {name} table metadata is not one ERPClaw writes")
        f = path / "tables" / f"{name}.jsonl"
        try:
            lines = f.read_text(encoding="utf-8").split("\n") if f.is_file() else None
            if lines and lines[-1] == "":
                lines.pop()  # exactly one final LF; Unicode separators within a JSON string are data
        except (OSError, UnicodeError):
            raise BackupRefused(f"the backup's {name} table could not be read") from None
        if lines is None or len(lines) != meta.get("rows") or _sha(lines) != meta.get("sha256"):
            raise BackupRefused(f"the backup is damaged: tables/{name}.jsonl does not match its manifest")
        try:
            rows = _rows(lines)
        except ValueError:
            raise BackupRefused(f"the backup's {name} table does not hold readable rows") from None
        if any(not isinstance(row, dict) for row in rows):
            raise BackupRefused(f"the backup's {name} table does not hold object rows")
        files[name] = lines
    if VERSION_TABLE not in files:
        raise BackupRefused("the backup has no migration history; it is not a backup of ERPClaw's books")
    if any(set(row) != {"version_num"} or not isinstance(row["version_num"], str)
           for row in _rows(files[VERSION_TABLE])):
        raise BackupRefused("the backup's migration history is not one ERPClaw writes")
    return manifest, files


def accept(manifest: dict, files: dict[str, list[str]]) -> Revisions:
    """The revisions to restore at, when this installation can take them; else a plain refusal."""
    from .plugins import REGISTRY

    core_chain, plugin_chains = chains()
    rows = _versions(files[VERSION_TABLE])
    if manifest.get("core_revision") not in core_chain:
        raise BackupRefused(NEWER)
    _refuse_left_out(_rows(files.get("plugin_install", [])), files)  # first: it names what failed
    sv = manifest.get("schema_version")
    if sv is not None:  # acceptance reads the books' schema version, never the program that wrote the backup
        if not isinstance(sv, dict) or not isinstance(sv.get("plugins"), dict):
            raise BackupRefused("the backup's schema version is not one ERPClaw writes")
        if sv.get("core_revision") not in core_chain:
            raise BackupRefused(NEWER)
        for name, rev in sorted(sv["plugins"].items()):
            if name not in plugin_chains:
                raise BackupRefused(f"The backup uses the {name} app, which this ERPClaw does not have.")
            if rev not in plugin_chains[name]:
                raise BackupRefused(f"The backup's {name} app is at a revision this ERPClaw's {name} app does "
                                    f"not have ({rev}); it may be from a newer ERPClaw.")
    try:
        revisions = classify(rows)
    except BackupRefused as e:
        raise BackupRefused(f"The backup's books are at a revision this ERPClaw does not have: {e}") from None
    if revisions.core != manifest["core_revision"] or (
            sv is not None and (sv.get("core_revision"), sv["plugins"]) != (revisions.core, revisions.plugins)):
        raise BackupRefused("the backup's manifest does not match its own migration history")
    records = _rows(files.get("plugin_install", []))
    if records != manifest.get("plugins"):
        raise BackupRefused("the backup's app install records differ from its manifest")
    for rec in records:
        if not isinstance(rec.get("name"), str) or not isinstance(rec.get("version"), str):
            raise BackupRefused("the backup's app install record is not one ERPClaw writes")
        p = REGISTRY.plugins.get(rec.get("name"))
        if p is None:
            raise BackupRefused(f"The backup uses the {rec.get('name')} app, which this ERPClaw does not have.")
        try:
            newer = Version(str(rec.get("version"))) > Version(p.version)
        except InvalidVersion:
            raise BackupRefused(f"the backup's {p.name} app record has no version ERPClaw writes") from None
        if newer:
            raise BackupRefused(NEWER)
    if "erpclaw_books" not in files:
        raise BackupRefused("the backup does not carry this engine's ownership mark")
    if core_chain.index(revisions.core) > core_chain.index("0011"):
        # 0011 deliberately cannot convert existing books to ledger format 2. Even an ownership mark or an
        # identity without a company makes them existing books. Only migration history and seeded currencies
        # may be present in an empty schema; _load still checks its exact tables, columns and seeded rows.
        if any(lines for name, lines in files.items() if name not in (VERSION_TABLE, "currency")):
            raise BackupRefused(BEFORE_FORMAT_2)
        if manifest.get("ownership") != [] or manifest.get("books_id") is not None:
            raise BackupRefused("the empty backup's ownership or identity differs from its manifest")
    else:
        _require_mark(files)
        if "books_identity" in files:
            _require_identity(manifest, files)
    return revisions


# --- loading and proving at the recorded revision ------------------------------------------------------------------

def _columns(lines: list[str]) -> list[str] | None:
    """A table's columns in the backup's own order, from its first row; None when it has none."""
    return list(json.loads(lines[0])) if lines else None


def _plugin_triggers(conn: Connection, books: Reflected) -> list[tuple]:
    """The row triggers on plugin-owned tables: name, table, definition and whether enabled (as `backup.restore`
    reads them)."""
    names = {name for name, owner in books.owners.items() if owner != "core"}
    if not names:
        return []
    rows = conn.execute(text(
        "SELECT t.tgname, c.relname, pg_get_triggerdef(t.oid), t.tgenabled <> 'D' FROM pg_trigger t "
        "JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE NOT t.tgisinternal AND n.nspname = current_schema() ORDER BY t.tgname")).all()
    return [tuple(r) for r in rows if r[1] in names]


def _set_triggers(conn: Connection, triggers: list[tuple], state: str) -> None:
    """In the restore's own transaction on a staging database no other session can reach: the plugin tables'
    transition rules do not apply to a copy of a state. Keys, CHECKs and core's triggers stay on."""
    for table in sorted({t for _, t, _, _ in triggers}):
        conn.exec_driver_sql(f'ALTER TABLE "{table}" {state} TRIGGER USER')


def _load(conn: Connection, books: Reflected, files: dict[str, list[str]]) -> None:
    """Every row of the backup into the schema at its recorded revision, by the backup's own column lists. Rows the
    migrations wrote themselves (the seeded currencies, the version rows) are compared, never inserted; currency rows
    that differ by book are made the backup's (backup.currency_rows_differ_by_book)."""
    if set(books.tables) != set(files):
        raise BackupRefused("the backup's tables are not the tables of the revision it records "
                            f"(only in the backup: {sorted(set(files) - set(books.tables))}; "
                            f"only at the revision: {sorted(set(books.tables) - set(files))})")
    # Check seeded tables as well, before using the backup's column order to select any values.
    for name, table in books.tables.items():
        if any(set(row) != set(table.c.keys()) for row in _rows(files[name])):
            raise BackupRefused(f"the backup's {name} rows do not have the columns of the revision it records")
    seeded = {name for name, t in books.tables.items()
              if conn.execute(select(func.count()).select_from(t)).scalar()}
    for name in sorted(seeded):
        replayed = dump(conn, books.tables[name], _columns(files[name]) or key_order(books.tables[name]))
        if name == "account_role":
            restore_account_roles(conn, books.tables[name], files, replayed)
            continue
        if replayed == files[name]:
            continue
        differ = currency_rows_differ_by_book(files[name], replayed) if name == "currency" else None
        if differ is None:
            raise BackupRefused(f"the backup's {name} rows differ from the ones its recorded revision makes")
        restore_currency_rows(conn, books.tables[name], *differ)
    triggers = _plugin_triggers(conn, books)
    _set_triggers(conn, triggers, "DISABLE")
    order = next(iter(books.tables.values())).metadata.sorted_tables  # foreign-key order, from the catalog
    for table in order:
        if table.name in seeded:
            continue
        columns = {c.name: c for c in table.columns}
        rows = _rows(files[table.name])
        try:
            values = [{name: _decode(r[name], columns[name].type) for name in columns}
                      for r in restore_order(table, rows)]
        except (TypeError, ValueError):
            raise BackupRefused(f"the backup's {table.name} rows have invalid values") from None
        if not values:
            continue
        try:
            conn.execute(table.insert(), values)
        except DBAPIError as e:  # a key, CHECK or trigger refused a row: the backup breaks a rule
            raise BackupRefused(f"the backup's {table.name} rows break the database's rules "
                                f"({type(e.orig).__name__}: {str(e.orig).splitlines()[0]})") from None
    if {"account", "account_role"} <= books.tables.keys():
        check_account_roles(conn, books.tables["account"], books.tables["account_role"])
    _set_triggers(conn, triggers, "ENABLE")
    if _plugin_triggers(conn, books) != triggers:
        raise BackupRefused("restore could not put back the app tables' triggers exactly")


def _prove(conn: Connection, files: dict[str, list[str]]) -> None:
    """The book diff at the recorded revision: every table, read back from the catalog's schema, dumps exactly as the
    backup holds it, byte for byte, each row's columns in the backup's own order."""
    books = reflect(conn)
    if set(books.tables) != set(files):
        raise BackupRefused("the restored books do not have the backup's tables")
    for name, table in sorted(books.tables.items()):
        if dump(conn, table, _columns(files[name]) or key_order(table)) != files[name]:
            raise BackupRefused(f"the restored {name} differs from the backup at its revision")


# --- migrating to this installation's head --------------------------------------------------------------------------

def _refresh_install_records(conn: Connection, *, trial: bool = False) -> None:
    """Each plugin's install record to the installed version and digests, its lifecycle status kept, as an
    update's first start refreshes them: the engine's opening check compares them. An outside app's
    record moves only under a matching approval in the restored books themselves. A trial's copy is dropped and
    is made before the owner's card, so it asks for none."""
    from . import admission, models as m
    from .books_update import _reconcile_roles
    from .manifest import PUBLISHER
    from .plugins import REGISTRY, _usable_approval

    approvals = admission.read_approvals(conn)
    marked = demo_from_birth(conn)
    for name, ver, mdig, adig in conn.execute(select(
            m.plugin_install.c.name, m.plugin_install.c.version, m.plugin_install.c.manifest_digest,
            m.plugin_install.c.artifact_digest)).all():
        p = REGISTRY.plugins[name]  # accept() refused a plugin this installation lacks
        now = (p.version, p.manifest.digest(), p.artifact_digest)
        if (ver, mdig, adig) != now:
            if p.manifest.publisher != PUBLISHER and not trial:
                if _usable_approval(p, approvals, marked) is None:
                    raise BackupRefused(
                        f"The backup's {name} app files differ from its record, and the backup holds no "
                        "matching approval for the exact files in the restored books.")
            _reconcile_roles(conn, p)
            conn.execute(update(m.plugin_install).where(m.plugin_install.c.name == name).values(
                version=now[0], manifest_digest=now[1], artifact_digest=now[2]))


def _missing_branches(conn: Connection, *, candidate: str | None = None) -> list[str]:
    """Loaded plugins the restored books never recorded, in migration order, by the update's one rule.

    Empty rows (no company setup yet) give no missing plugins: the setup installs them later as in a fresh
    install. A real mail sender stays unrecorded, as after an update. A trial names its `candidate`: that app is
    taken whatever the books hold, with the apps it depends on that they never recorded, since it is the app the
    trial is there to try, on a copy that is dropped.
    """
    from . import admission, models as m
    from .books_update import _missing_plugins
    from .plugins import REGISTRY, _remember_approvals, migration_order

    rows = {r["name"]: dict(r) for r in conn.execute(select(m.plugin_install)).mappings()}
    # The restored books' own approvals, read on the staged connection: an
    # approval from the live books never stands for these.
    _remember_approvals(admission.read_approvals(conn), demo_from_birth(conn))
    missing = _missing_plugins(rows)
    if candidate is None:
        return missing
    wanted, todo = set(missing), [candidate]
    while todo:
        name = todo.pop()
        if name != "core" and name not in rows:
            wanted.add(name)
        todo.extend(REGISTRY.plugins[name].manifest.depends)
    return migration_order(wanted)


def _install_missing(conn: Connection, missing: list[str], *, trial: bool = False) -> None:
    """Each missing plugin's branch to its head, then its record switched off, as books_update.update does.

    An outside app is recorded only under a matching approval read again from
    the staged rows here; a trial's dropped copy asks for none."""
    from . import admission
    from .manifest import PUBLISHER
    from .plugins import REGISTRY, _usable_approval, record_disabled

    approvals = admission.read_approvals(conn)
    marked = demo_from_birth(conn)
    for name in missing:  # in migration order: branch, then its record, switched off
        p = REGISTRY.plugins[name]
        if p.manifest.publisher != PUBLISHER and not trial:
            if _usable_approval(p, approvals, marked) is None:
                raise BackupRefused(
                    f"The backup holds no matching approval for the {name} app in the restored books.")
        if p.migrations is not None:
            upgrade_plugin(conn, name)
        record_disabled(conn, p)


def _schema_at(conn: Connection, recorded: Revisions) -> None:
    """The schema at the recorded revisions: core's, then each app's, in migration order, since an app's table may
    hold a key into another app's."""
    from .plugins import migration_order

    upgrade(conn, recorded.core)
    for name in migration_order(recorded.plugins):
        upgrade(conn, recorded.plugins[name])


def _migrate(conn: Connection, recorded: Revisions) -> Revisions:
    from .plugins import migration_order

    try:
        upgrade(conn)  # core to this installation's head
        for name in migration_order(recorded.plugins):
            upgrade(conn, f"{name}@head")  # each plugin branch the books hold
    except DBAPIError:
        # In particular, core's ledger-format boundary deliberately refuses populated pre-format-2 books.
        # Never bypass a migration's preconditions or publish a partially migrated copy.
        raise BackupRefused("This backup's books cannot be upgraded by this ERPClaw.") from None
    migrated = classify(applied_revisions(conn))
    core_chain, plugin_chains = chains()
    if migrated.core != core_chain[0] or any(rev != plugin_chains[n][0] for n, rev in migrated.plugins.items()) \
            or set(migrated.plugins) != set(recorded.plugins):
        raise BackupRefused("the migrations did not bring the restored books to this ERPClaw's revisions")
    return migrated


def _migrated_with_missing(conn: Connection, recorded: Revisions, missing: list[str]) -> Revisions:
    """The published revisions after the missing branches: exactly the recorded plus the missing ones, all at head."""
    from .plugins import REGISTRY

    migrated = classify(applied_revisions(conn))
    core_chain, plugin_chains = chains()
    expected = set(recorded.plugins) | {n for n in missing if REGISTRY.plugins[n].migrations is not None}
    if migrated.core != core_chain[0] or any(rev != plugin_chains[n][0] for n, rev in migrated.plugins.items()) \
            or set(migrated.plugins) != expected:
        raise BackupRefused("the migrations did not bring the restored books to this ERPClaw's revisions")
    return migrated


def _run_restore_backfills(conn: Connection, recorded: Revisions, migrated: Revisions) -> None:
    """The registered Python backfills for the revisions this restore applied: core's, then each app's, each
    chain oldest first.

    The registry ships empty, so this runs nothing until an entry is registered for an applied revision.
    """
    from . import backfills as backfills_mod

    run = backfills_mod.in_run_order(_applied_revisions(recorded, migrated))
    if run:
        backfills_mod.run_backfills(conn, run)


def _void_authentication(conn: Connection) -> None:
    """Only after the exact proof: copied credentials must be dead before the new books can serve."""
    from .restore_auth import invalidate_authentication

    invalidate_authentication(conn)


def _require_backup_approvals(files: dict[str, list[str]], recorded: Revisions, approvals: tuple,
                              marked: bool) -> None:
    """Every outside app the backup records, or holds a migration branch of, needs the backup's own approval
    for the loaded files before any of its code runs on a staged copy: an approval the live books hold, or a
    record that already matches the loaded files, stands for nothing here."""
    from .manifest import PUBLISHER
    from .plugins import REGISTRY, _usable_approval

    names = {rec["name"] for rec in _rows(files.get("plugin_install", []))} | set(recorded.plugins)
    for name in sorted(names):
        p = REGISTRY.plugins[name]  # accept() refused an app this installation lacks
        if p.manifest.publisher != PUBLISHER and _usable_approval(p, approvals, marked) is None:
            raise BackupRefused(f"The backup uses the {name} app, and holds no matching approval for the exact "
                                "files of that app here. Nothing was restored.")


# --- the route -----------------------------------------------------------------------------------------------------

def restore(path: Path, target: "NewPostgresDatabase | NewSqliteFile") -> UpgradedRestore:
    """Restore the backup at `path` into new books at its recorded revisions, prove them, migrate them to this
    installation's head, check them, and publish them under `target`'s name. Takes no engine and reads no books URL:
    it never opens the books in use, and it never switches to the new ones.

    A SQLite target refuses before any write, with the one SQLite sentence: this route replays PostgreSQL
    revisions, which SQLite books never run.
    """
    from . import admission
    from .db import DEMO_MARK, demo_identity

    if isinstance(target, NewSqliteFile):
        raise BackupRefused(SQLITE_RESTORE_MESSAGE)
    from .grants import apply_grants, revoke_consent_executors
    from .plugins import BooksRefused, check_books, load_plugins

    path = Path(path)
    manifest, files = read(path)
    # The pre-import check reads the backup's own approval rows, marks and
    # identity, so an approval from the live books never stands for the
    # restored ones, and only a backup of demo books counts as demo books. In a
    # process that already loaded its registry that first load returns at
    # once, so the recorded apps are matched against the same rows again before
    # anything is staged; an app this process did not load refuses at accept().
    backup_approvals = _backup_approvals(files)
    backup_marks = {row.get("mark") for row in _rows(files.get("erpclaw_books", []))}
    backup_ids = [row.get("books_id") for row in _rows(files.get("books_identity", []))]
    backup_marked = DEMO_MARK in backup_marks and len(backup_ids) == 1 and demo_identity(backup_ids[0])
    backup_versions = {row["name"]: row["version"] for row in _rows(files.get("plugin_install", []))}
    admission.set_books_approvals(backup_approvals, backup_marked, backup_versions,
                                  server=(target.server_url, target.name))
    try:
        load_plugins()
    finally:
        admission.clear_books_approvals()
    recorded = accept(manifest, files)
    _require_backup_approvals(files, recorded, backup_approvals, backup_marked)
    digest = _digest(manifest)
    stored = None
    if files.get("file_object"):  # from 0010; the books' identity (0006) is then in the backup too
        stored = files_mod.RestoreFiles(path / "files", _rows(files["file_object"]), target.name,
                                        _require_identity(manifest, files))
        try:
            stored.check_backup()  # before anything is staged
        except files_mod.FileCheckFailed as e:
            raise BackupRefused(f"the backup's files do not match its rows: {e}") from None
    stage = _PostgresStage(target, digest)
    engine = None
    publishing = False
    try:
        engine = stage.engine()
        with engine.connect() as conn:
            stage.begin(conn)  # 1. the schema at the recorded revisions and the rows, in one transaction
            _schema_at(conn, recorded)
            books = reflect(conn)
            if books.revisions != recorded:
                raise BackupRefused("the new database is not at the backup's recorded revisions")
            _load(conn, books, files)
            stage.check(conn)
            conn.commit()
            _hook("restored", stage=stage)

            conn.begin()  # 2. the proof, at the recorded revision, of what was committed
            stage.check(conn)
            _prove(conn, files)
            _hook("proved", conn=conn, stage=stage)
            conn.rollback()

            conn.begin()  # 3. the migrations to head and the checks, in one transaction
            stage.check(conn)
            migrated = _migrate(conn, recorded)
            if not files["erpclaw_books"]:  # accept permits this only for an empty pre-format-2 schema
                from .db import OWNER_MARK, books_identity, owner

                # As at first initialisation, but only after the empty schema crossed the format boundary.
                conn.execute(owner.insert().values(mark=OWNER_MARK))
                conn.execute(books_identity.insert().values(id=1, books_id=str(uuid.uuid4())))
            _void_authentication(conn)
            _hook("migrating", conn=conn, stage=stage)
            try:
                missing = _missing_branches(conn)
                _install_missing(conn, missing)
            except DBAPIError:
                raise BackupRefused("This backup's books cannot be upgraded by this ERPClaw.") from None
            migrated = _migrated_with_missing(conn, recorded, missing)
            _refresh_install_records(conn)
            _run_restore_backfills(conn, recorded, migrated)
            _integrity(conn)
            try:
                check_books(conn)  # the install records open with this engine
            except BooksRefused as e:
                raise BackupRefused(f"the restored app install records do not open with this engine: {e}") from None
            upgraded_audit = None
            if "hosted_books_consent" in files:
                # The audit rows the migrations this restore applied wrote on the way to head (actor 'upgrade', each
                # naming its revision, none about the consent; such as the ISO currency revision's rows) join the
                # backup's before the consent proof below; any other change to the audit log refuses the restore.
                upgraded_audit = _upgraded_audit(files["audit_log"], _dump(conn, metadata.tables["audit_log"]),
                                                 _applied_revisions(recorded, migrated))
            conn.execute(text("SELECT erpclaw_hosted_consent_restore_withdraw()"))
            revoke_consent_executors(conn)
            if target.runtime_role:
                apply_grants(conn, target.runtime_role)
            stage.check(conn)
            conn.commit()
        _hook("migrated", stage=stage)
        if "hosted_books_consent" in files:
            with engine.connect() as conn:
                stage.check(conn)
                if not _matches_restored_consent(files | {"audit_log": upgraded_audit}, conn):
                    raise BackupRefused("the committed hosted consent differs from the backup")
        engine.dispose()
        engine = None
        if stored is not None and stored.refs:  # the files first, under the new name; then the database
            with stage.admin.connect() as c:
                server = files_mod.server_identity(c)
            try:
                stored.stage(server, digest)
                stored.publish()
            except files_mod.FileCheckFailed as e:
                raise BackupRefused(f"the files could not be restored: {e}") from None
        publishing = True  # from here the database may be published, even when publish raises
        location = stage.publish()
        if stored is not None:
            stored.finish()
    except BaseException as e:
        if engine is not None:
            engine.dispose()
        if publishing:  # the books may exist: their files stay; the cleanup clears the marker, or the root if not
            if stored is not None:
                stored.release()
            stage.cleanup()  # drops the staging database only if it was never renamed into the books
            raise
        if not isinstance(e, BackupRefused) or "check it with verify" not in str(e):
            if stored is not None:
                stored.abandon()  # the database was not published: the files it staged or published go too
            left = stage.cleanup()
            if left and isinstance(e, BackupRefused):
                raise BackupRefused(f"{e} (staging left for an administrator: {left})") from None
        raise
    finally:
        stage.close()
    return UpgradedRestore(location, digest, recorded, migrated)


class TrialCopy(_PostgresStage):
    """An app trial's private copy, held by the process that asks for the trial and never imports the app.

    It makes the empty staging database and a temporary role that owns nothing else, belongs to no other role and
    may make neither roles nor databases. PostgreSQL lets any login open every database that PUBLIC may connect
    to, the books among them, so the role's login lives only until the trial's process has opened its one session
    on the copy (`OpenCopy`): `close_login` ends it before that process loads the app. From then on the role can
    open no database at all and cannot give itself a login again, and what the app's process holds is that one
    session. `drop` removes the database and the role; a copy that cannot be made is dropped before this refuses.
    """

    def __init__(self, server_url: str, digest: str):
        self.role = None
        try:
            super().__init__(NewPostgresDatabase(server_url, PG_TRIAL_NAME + secrets.token_hex(8)), digest)
            self.login = self._make_role()
        except BaseException as e:
            left = self.drop()
            if left or left is None:
                e.add_note(f"{_LEFT}{', '.join(left) if left else 'a private copy of the books'}")
                log.warning("The trial's copy could not be removed (%s).", ", ".join(left or ()) or "not confirmed")
            raise

    def _make_role(self) -> dict:
        """The temporary role, its rights on the copy and the one login the trial's process opens the copy with."""
        role, password = trial_role(self.name), secrets.token_hex(32)
        with self.admin.connect() as c:
            if not c.exec_driver_sql("SELECT rolcreaterole OR rolsuper FROM pg_roles "
                                     "WHERE rolname = current_user").scalar():
                raise BackupRefused("the owner role needs CREATEROLE to try an app on a private copy of the books")
            until = c.exec_driver_sql("SELECT (now() + interval '10 minutes')::text").scalar()
            try:
                c.exec_driver_sql(f"CREATE ROLE {_q(role)} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION "
                                  f"NOBYPASSRLS CONNECTION LIMIT 1 PASSWORD '{password}' VALID UNTIL '{until}'")
            except DBAPIError:  # its text would show the statement, password and all
                raise BackupRefused("the temporary role for the private copy could not be made") from None
            self.role = role
            c.exec_driver_sql(f"GRANT {_q(role)} TO CURRENT_USER")  # so the owner may end its sessions
            c.exec_driver_sql(f"GRANT ALL ON DATABASE {_q(self.name)} TO {_q(role)}")
        engine = self.engine()
        try:
            with engine.begin() as conn:
                self._on_staging(conn)
                conn.exec_driver_sql(f"GRANT ALL ON SCHEMA public TO {_q(role)}")
        finally:
            engine.dispose()
        # A client certificate of the owner is a login of the owner: it is not handed on.
        url = self.url.set(username=role, password=password, database=self.name).difference_update_query(
            ("sslcert", "sslkey"))
        return {"url": url.render_as_string(hide_password=False), "oid": self.oid, "name": self.target.name}

    def close_login(self) -> None:
        """End the role's login, for this copy and for every other database; its open session stays."""
        with self.admin.connect() as c:
            c.exec_driver_sql(f"ALTER ROLE {_q(self.role)} NOLOGIN PASSWORD NULL")
            if c.exec_driver_sql("SELECT rolcanlogin FROM pg_roles WHERE rolname = %(r)s",
                                 {"r": self.role}).scalar() is not False:
                raise BackupRefused("the temporary login of the private copy could not be closed")

    def drop(self) -> tuple[str, ...] | None:
        """End the copy's sessions, then drop the copy and its role. Returns the names that stay, or None when the
        server cannot be asked. Dropping again is harmless."""
        made = getattr(self, "name", None)
        if made is None:  # refused before anything was made
            self._close()
            return ()
        base = made.removesuffix("_b")
        try:
            with self.admin.connect() as c:
                found = c.exec_driver_sql("SELECT datname, oid FROM pg_database WHERE datname IN (%(a)s, %(b)s)",
                                          {"a": base, "b": base + "_b"}).all()
                for _name, oid in found:  # the app's process has ended, but its session may outlive it
                    try:
                        c.exec_driver_sql(
                            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datid = %(o)s "
                            "AND pid <> pg_backend_pid() AND usesysid IS NOT NULL", {"o": oid})
                    except DBAPIError:
                        pass  # not ours to end: the drop below says whether it is in the way
            left = [name for name, _oid in found if not self._drop_database(name)]
            if not left and self.role is not None:
                with self.admin.connect() as c:
                    try:
                        drop_trial_role(c, self.role)
                    except DBAPIError:
                        left.append(self.role)
        except Exception:  # noqa: BLE001 - the caller says the drop could not be confirmed
            return None
        finally:
            self._close()
        return tuple(left)

    def _drop_database(self, name: str) -> bool:
        from .backup import clean_staging

        for _attempt in range(50):
            try:
                clean_staging(name, self.target.server_url)
                return True
            except Exception:  # noqa: BLE001 - a copy that cannot be dropped is named, never hidden
                time.sleep(0.1)
        return False

    def _close(self) -> None:
        for engine in (getattr(self, "admin", None), getattr(self, "tx", None)):
            if engine is not None:
                engine.dispose()


class OpenCopy(_PostgresStage):
    """A `TrialCopy` as the process that runs the app holds it: one open session on the copy and no login.

    Its maker closes the login before the app loads, and drops the copy after this process has ended, so there is
    nothing to publish or drop here. The engine's address is empty, and the session cannot be opened again."""

    def __init__(self, login: dict):
        opener = create_engine(make_url(login["url"]), poolclass=NullPool, hide_parameters=True)
        args, options = opener.dialect.create_connect_args(opener.url)
        try:
            self._session = opener.dialect.connect(*args, **options)
        except Exception:  # noqa: BLE001 - the server's own words would name the login
            raise BackupRefused("the private copy of the books could not be opened") from None
        self.target = NewPostgresDatabase("", login["name"])
        self.oid = login["oid"]
        self.name = login["name"]
        self.trusted = self.closed_admission = True

    def engine(self) -> Engine:
        return create_engine("postgresql+psycopg://", creator=lambda: self._session, poolclass=StaticPool,
                             hide_parameters=True)

    def stop(self) -> None:
        self._session.cancel()  # on the session's own cancel key; no login is needed

    def cleanup(self) -> None:
        return None  # the maker drops it

    def close(self) -> None:
        self._session.close()


class _TrialTimedOut(Exception):
    """The trial passed its time limit; the copy is dropped before the refusal is reported."""


def _loaded_candidate(record):
    """The loaded app that is exactly what the signing record names; else nothing is tried."""
    from .plugins import REGISTRY

    p = REGISTRY.plugins.get(record.name)
    if (p is None or canonicalize_name(p.manifest.distribution) != canonicalize_name(record.distribution)
            or Version(p.version) != Version(record.version)
            or p.manifest.digest() != record.statement.manifest_digest or p.artifact_digest != record.files_digest):
        raise BackupRefused(f"The {record.name} app to try is not loaded as its signing record names it; "
                            "nothing was tried.")
    return p


def _stop_work(finished: threading.Event, holder: dict) -> None:
    """Stop an unfinished trial: end the copy's database sessions, so a stalled migration unwinds or fails on
    them, and give the work a short time to do so before the copy is dropped under it. A copy that is still being
    made is waited for longer, since it cannot be dropped before it exists."""
    stage = holder.get("stage")
    if isinstance(stage, OpenCopy):
        try:
            stage.stop()
        except Exception:  # noqa: BLE001 - best effort; the copy's maker ends the session
            pass
    elif stage is not None:
        try:
            with stage.admin.connect() as c:
                c.exec_driver_sql("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                                  "WHERE datid = %(o)s AND pid <> pg_backend_pid() "
                                  "AND (backend_type = 'client backend' OR (backend_type IS NULL "
                                  "AND usesysid IS NOT NULL))", {"o": stage.oid})
        except Exception:  # noqa: BLE001 - best effort; the guarded drop reports what it could not do
            pass
    finished.wait(_UNWIND_S)
    if holder.get("stage") is None:
        finished.wait(_STAGING_S)


def _drop_copy(holder: dict) -> str | None:
    """Close and drop the trial's copy; the name of a copy that could not be dropped."""
    stage = holder.get("stage")
    if stage is None:
        return None
    engine = holder.get("engine")
    if engine is not None:
        try:
            engine.dispose()  # already disposed on the ordinary path; disposing again is harmless
        except Exception:  # noqa: BLE001 - the guarded drop still runs
            pass
    try:
        return stage.cleanup()
    finally:
        stage.close()


_UNWIND_S = 2.0  # for stopped work to unwind
_STAGING_S = 30.0  # for a copy still being made when the trial is stopped
_LEFT = "staging left for an administrator: "
_UNMADE = ("A private copy was still being made on the database server; it is dropped when it arrives, and if "
           "this program ends first an administrator has to remove it.")


def trial(path: Path, target: NewPostgresDatabase | OpenCopy, *, candidate, timeout_seconds: float = 600.0,
          progress: Callable[[str], None] | None = None) -> TrialResult:
    """Try this installation's migrations and the `candidate` app's on a private copy of the backup at `path`.

    `candidate` is the signing record (`admission.AdmissionRecord`) of an app this process has loaded
    (`admission_child.load_candidate_set`, in a child process). A process that runs an app nobody has approved
    passes the `OpenCopy` it opened before it loaded the app, so it holds no login; with a `NewPostgresDatabase`
    this makes and drops the copy itself, with that address's login in the same process. The copy is staged, loaded and proven at the
    backup's recorded revisions exactly as `restore` proves it, then migrated to head: the candidate's branch
    always runs, and an app the backup never recorded gets a switched-off record, as an update leaves it.
    Nothing is published: the staging connection is closed, its engine disposed of and the copy dropped before
    this returns or refuses, on a pass, a failure, the time limit or an interrupt; a copy that cannot be
    dropped is named. The backup is left as it was, for another try. Each step is reported through `progress`,
    one line at a time; the work runs against `timeout_seconds` and is stopped when the limit passes.
    """
    from .plugins import BooksRefused, check_books, load_plugins

    load_plugins()
    app = _loaded_candidate(candidate)
    path = Path(path)
    manifest, files = read(path)
    recorded = accept(manifest, files)
    digest = _digest(manifest)
    if files.get("file_object"):  # the same file checks as restore, before anything is staged; never staged here
        stored = files_mod.RestoreFiles(path / "files", _rows(files["file_object"]), target.name,
                                        _require_identity(manifest, files))
        try:
            stored.check_backup()
        except files_mod.FileCheckFailed as e:
            raise BackupRefused(f"the backup's files do not match its rows: {e}") from None

    def report(line: str) -> None:
        if progress is not None:
            progress(line)

    deadline = time.monotonic() + timeout_seconds
    holder: dict = {}
    stopping = threading.Event()  # the work goes no further
    abandoned = threading.Event()  # the caller no longer waits for the copy
    handover = threading.Lock()  # the copy goes to the caller, or its maker drops it

    def within() -> None:
        if stopping.is_set() or time.monotonic() > deadline:
            raise _TrialTimedOut

    def run() -> TrialResult:
        from . import models as m

        within()
        report("staging a private copy of the books")
        stage = target if isinstance(target, OpenCopy) else _PostgresStage(target, digest)
        with handover:
            late = abandoned.is_set()
            if not late:
                holder["stage"] = stage
        if late:  # the caller has stopped waiting
            left = _drop_copy({"stage": stage})
            if left:
                log.warning("The trial's copy could not be removed (%s%s).", _LEFT, left)
            raise _TrialTimedOut
        engine = stage.engine()
        holder["engine"] = engine
        try:
            with engine.connect() as conn:
                within()
                report("loading the backup into the copy")
                stage.begin(conn)  # the schema at the recorded revisions and the rows, in one transaction
                _schema_at(conn, recorded)
                books = reflect(conn)
                if books.revisions != recorded:
                    raise BackupRefused("the new database is not at the backup's recorded revisions")
                _load(conn, books, files)
                stage.check(conn)
                conn.commit()
                _hook("restored", stage=stage)

                within()
                report("proving the copy against the backup")
                conn.begin()  # the proof, at the recorded revision, of what was committed
                stage.check(conn)
                _prove(conn, files)
                _hook("proved", conn=conn, stage=stage)
                conn.rollback()

                within()
                report("migrating the copy")
                conn.begin()  # the migrations to head and the checks, in one transaction
                stage.check(conn)
                try:
                    _migrate(conn, recorded)
                    _hook("migrating", conn=conn, stage=stage)
                    missing = _missing_branches(conn, candidate=app.name)
                    _install_missing(conn, missing, trial=True)
                    if app.name not in missing and app.migrations is not None:
                        upgrade_plugin(conn, app.name)  # a new version of a recorded app: its branch, to head
                except BackupRefused:
                    raise
                except Exception:  # a migration's own failure, after it started
                    raise BackupRefused("This backup's books cannot be upgraded by this ERPClaw. "
                                        "Your books have not been changed.") from None
                within()
                report("checking the migrated copy")
                migrated = _migrated_with_missing(conn, recorded, [*missing, app.name])
                try:
                    _refresh_install_records(conn, trial=True)
                except BooksRefused as e:
                    raise BackupRefused(str(e)) from None
                _integrity(conn)
                try:
                    check_books(conn)  # the install records open with this engine
                except BooksRefused as e:
                    raise BackupRefused(f"the migrated copy's app install records do not open with this "
                                        f"engine: {e}") from None
                installs = {name: status for name, status in
                            conn.execute(select(m.plugin_install.c.name, m.plugin_install.c.status)).all()}
                if app.name not in installs or (app.migrations is not None and app.name not in migrated.plugins):
                    raise BackupRefused(f"The {app.name} app was not tried on the copy of the books.")
                _hook("checked", conn=conn, stage=stage)
                stage.check(conn)
                conn.commit()
            _hook("migrated", stage=stage)
            return TrialResult(digest, recorded, migrated, installs, app.name, candidate.files_digest)
        finally:
            engine.dispose()

    # The work says when it has ended: after an interrupted join, the thread's own state cannot be relied on.
    finished = threading.Event()

    def work() -> None:
        try:
            holder["result"] = run()
        except BaseException as e:  # noqa: BLE001 - reported to the caller after the cleanup below
            holder["error"] = e
        finally:
            finished.set()

    report("checked the backup")
    worker = threading.Thread(target=work, daemon=True)
    expired = False
    interrupted: BaseException | None = None
    left = None
    unmade = False
    try:
        worker.start()
        while not finished.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                expired = True
                break
            finished.wait(min(remaining, 0.05))
    except BaseException as e:  # an interrupt: the copy is dropped before it travels on
        interrupted = e
        raise
    finally:
        stopping.set()
        try:
            if worker.ident is not None and not finished.is_set():
                _stop_work(finished, holder)
        finally:  # even a second interrupt, while the work unwinds, leaves the drop to run
            with handover:
                abandoned.set()
            unmade = worker.ident is not None and not finished.is_set() and holder.get("stage") is None
            try:
                if holder.get("stage") is not None:
                    report("removing the copy")
            except BaseException as e:  # noqa: BLE001 - raised below, after the copy is dropped
                holder.setdefault("error", e)
            finally:
                left = _drop_copy(holder)
                if interrupted is not None and (left or unmade):
                    words = f"The trial's copy could not be removed ({_LEFT}{left})." if left else _UNMADE
                    log.warning("%s", words)
                    interrupted.add_note(words)
    note = f" ({_LEFT}{left})" if left else (f" {_UNMADE}" if unmade else "")
    error = holder.get("error")
    if expired or isinstance(error, _TrialTimedOut):
        raise BackupRefused("The trial did not finish in time. Your books have not been changed." + note) from None
    if error is not None:
        if not note:
            raise error
        if isinstance(error, BackupRefused):
            raise BackupRefused(f"{error}{note}") from None
        raise BackupRefused(f"The trial stopped ({type(error).__name__}).{note}") from error
    if left:
        raise BackupRefused(f"the copy could not be removed ({_LEFT}{left}); your books have not been changed")
    return holder["result"]

"""Bring existing books up to the installed engine.

Owner command only, no card. Run `erpclaw-books-update` as the owner to bring
books whose plugin version, manifest or code differs from the recorded state
up to this engine: core migrations to head, then each plugin branch the books
hold to head in migration order, then each loaded plugin the books never
recorded (its branch to head, then its record, switched off), then the install
records to the new version and digests, then the runtime grants, then one
audit row per company.
One transaction as the owner login; any failure rolls everything back and
changes nothing.

Precondition: stop the books server and every writer before updating; the
command serializes with installs, not with a live old server.
"""
from __future__ import annotations

import json
import os
import stat
import re
import sys
from pathlib import Path

from sqlalchemy import inspect, select, text, update as sa_update
from sqlalchemy.engine import Connection, Engine

OWNER_ONLY = True

UPDATE_LOCK_KEY = 7_303_615_202

NEWER = "These books are newer than this engine. Update the engine first. Nothing was changed."
NO_CORE = "These books have no core migration history; they cannot be updated automatically. Nothing was changed."

USAGE = """usage: erpclaw-books-update [--apps-dir DIR] [--help]

Bring these books up to the installed engine: core migrations to head, then
each recorded app's branch to head in migration order, then the install
records to the new version and digests, then the runtime grants, then one
audit row per company. One transaction as the owner; any failure rolls back.
--apps-dir DIR names the approved apps folder; the folder alone approves
nothing, and these books' approvals still decide what loads.

Precondition: stop the books server and every writer before updating; the
command serializes with installs, not with a live old server.

On SQLite books the update makes its own backup beside the books file,
rebuilds the file beside it, proves the new books, then swaps it in.
If the update stops between the renames, run it again: it finishes the
swap from the .prev file before doing anything else."""


def _sanitize(value: object) -> str:
    """A message fit to show: never an address with a password, on one line."""
    msg = value if isinstance(value, str) else str(value)
    msg = re.sub(r"([a-zA-Z][a-zA-Z0-9+.\-]*://[^\s:/?#@'\"]*:)[^\s@'\"]+@", r"\1***@", msg)
    msg = re.sub(r"(password=)[^\s&'\"]+", r"\1***", msg, flags=re.IGNORECASE)
    return " ".join(msg.split())


def _fail(message: str) -> str:
    """One sanitized line ending in the books-unchanged sentence."""
    line = _sanitize(message) or "The books cannot be updated."
    if not line.endswith("Nothing was changed."):
        line = f"{line} Nothing was changed."
    return line


def _branch_head(branch) -> str:
    heads = [sc.revision for sc in branch if sc.is_head]
    return heads[0]


def _missing_plugins(rows: dict) -> list[str]:
    """Loaded plugins the books never recorded, in migration order, except a real mail sender.

    A mail connector that sends for real is the owner's choice, installed by them: the
    company install leaves it unrecorded (setup._install_plugins), and so does the update.
    Every other missing plugin is recorded switched off by the update, so a card can
    switch it on; without a record the tool list would offer a name the card refuses.
    Books with no record have had no company setup: they are left to it, which installs
    the plugins as in a fresh install, so empty rows give no missing plugins.
    """
    from .manifest import PUBLISHER
    from .plugins import REGISTRY, _process_approval_matches, migration_order

    if not rows:
        return []
    return migration_order([n for n in REGISTRY.order if n != "core" and n not in rows
                            and "send_message" not in REGISTRY.plugins[n].slots
                            and (REGISTRY.plugins[n].manifest.publisher == PUBLISHER
                                 or _process_approval_matches(REGISTRY.plugins[n]))])


def _preflight(conn: Connection) -> dict:
    """Refuse missing, unknowable or newer books; else the pending work.

    Returns the core revisions before and after, each recorded plugin's branch
    revision before and after (plugins with a branch only), the loaded plugins
    the books never recorded (their before is None), whether every record
    matches, and whether anything is pending. Raises BooksRefused before any
    write.
    """
    from . import admission, migrate
    from .db import demo_from_birth
    from .manifest import PUBLISHER
    from .plugins import (REGISTRY, BooksRefused, _branch_ids, _install_columns, _remember_approvals,
                          _usable_approval, left_out_words, missing_app_message)

    from packaging.version import InvalidVersion, Version

    # Named columns: these books may not hold the later ones yet; the update adds them below.
    rows = {r["name"]: dict(r) for r in conn.execute(select(*_install_columns())).mappings()} \
        if inspect(conn).has_table("plugin_install") else {}
    # These books' own approvals: remembered for the missing-plugin rule, and
    # matched below before any changed outside app is re-recorded.
    approvals = admission.read_approvals(conn)
    marked = demo_from_birth(conn)
    _remember_approvals(approvals, marked)
    for name in sorted(rows):
        p = REGISTRY.plugins.get(name)
        if p is None or p.manifest.publisher == PUBLISHER:  # a newer version of an outside app is the update's work
            words = left_out_words(name, rows[name]["version"], rows[name]["artifact_digest"], approvals)
            if words is not None:
                raise BooksRefused(words)
        if p is None:
            raise BooksRefused(missing_app_message(name, rows[name]["version"]))
    present = set(inspect(conn).get_table_names())
    applied = migrate.applied_revisions(conn)
    for name in sorted(REGISTRY.plugins):
        p = REGISTRY.plugins[name]
        if p.migrations is not None and present & set(p.manifest.owned_tables) \
                and not applied & _branch_ids(p.migrations):
            raise BooksRefused(
                f"These books have tables for app {name}, but their migration history for that "
                "app is missing, so the engine cannot update them. "
                "Nothing was changed.")
    core_set = set(migrate.core_revisions())
    known_plugin: set[str] = set()
    for p in REGISTRY.plugins.values():
        if p.migrations is not None:
            known_plugin |= set(_branch_ids(p.migrations))
    unknown = set(applied) - core_set - known_plugin
    from_core = migrate.applied_core_revision(conn)
    if from_core is None:
        if unknown:
            raise BooksRefused(NEWER)
        raise BooksRefused(NO_CORE)
    if unknown:
        raise BooksRefused(NEWER)
    for name in sorted(rows):
        p = REGISTRY.plugins[name]
        try:
            newer = Version(str(rows[name]["version"])) > Version(p.version)
        except InvalidVersion:
            raise BooksRefused(
                f"The books' {name} app record has no version ERPClaw writes. "
                "Nothing was changed.") from None
        if newer:
            raise BooksRefused(NEWER)
        p = REGISTRY.plugins[name]
        if p.manifest.publisher != PUBLISHER and (
                (rows[name]["version"], rows[name]["manifest_digest"], rows[name]["artifact_digest"],
                 rows[name]["after_core_revision"])
                != (p.version, p.manifest.digest(), p.artifact_digest, p.manifest.after_core_revision)):
            if _usable_approval(p, approvals, marked) is None:
                raise BooksRefused(
                    f"The app {name} files changed, and these books hold no approval for the exact files. "
                    "Nothing was changed.")
    to_core = migrate.core_head()
    befores: dict[str, str | None] = {}
    afters: dict[str, str] = {}
    pending = from_core != to_core
    for name in REGISTRY.order:
        if name not in rows:
            continue
        p = REGISTRY.plugins[name]
        if p.migrations is None:
            continue
        scripts = migrate.branch_scripts(p.migrations)
        head = _branch_head(scripts)
        ids = {sc.revision for sc in scripts}
        found = applied & ids
        before = next(iter(found)) if len(found) == 1 else None
        befores[name] = before
        afters[name] = head
        if before != head:
            pending = True
    missing = _missing_plugins(rows)
    if missing:
        pending = True
    for name in missing:
        p = REGISTRY.plugins[name]
        if p.migrations is None:
            continue
        befores[name] = None
        afters[name] = _branch_head(migrate.branch_scripts(p.migrations))
    match = True
    for name, r in rows.items():
        p = REGISTRY.plugins[name]
        if (r["version"], r["manifest_digest"], r["artifact_digest"], r["after_core_revision"]) != (
                p.version, p.manifest.digest(), p.artifact_digest, p.manifest.after_core_revision):
            match = False
            break
    if not pending and not match:
        pending = True
    return {"from_core": from_core, "to_core": to_core, "befores": befores, "afters": afters,
            "match": match, "pending": pending, "rows": rows, "missing": missing}


def update(engine: Engine, runtime_role: str) -> dict:
    """Bring the books on `engine` up to the installed engine, as the owner.

    Pre-flight on a read connection refuses missing, unknowable or newer
    books before any write. When nothing is pending and every record matches,
    returns {"updated": False} and touches nothing. Else, in one transaction:
    core to head, each plugin branch the books hold to head in migration order,
    each loaded plugin the books never recorded (its branch to head, then its
    record switched off), the install records to the running version and
    digests, the runtime grants, and one audit row per company; then verifies
    the heads and that the books open. Any failure rolls everything back.
    """
    from . import admission, backup_reflect, dialect, grants, migrate, plugins
    from . import common as common_mod
    from .manifest import PUBLISHER
    from . import db as db_mod
    from . import models as m

    if dialect.is_sqlite(engine):
        return _update_sqlite(engine)
    with db_mod.read_only(engine) as conn:
        plan = _preflight(conn)
    if not plan["pending"] and plan["match"]:
        return {"updated": False}
    with engine.begin() as conn:
        dialect.advisory_lock(conn, UPDATE_LOCK_KEY)
        plugins._lock_install_chains(conn)
        plan = _preflight(conn)
        if not plan["pending"] and plan["match"]:
            return {"updated": False}
        from_core, to_core = plan["from_core"], plan["to_core"]
        befores, afters, rows = plan["befores"], plan["afters"], plan["rows"]
        missing = plan["missing"]
        migrate.upgrade(conn)
        # The branches of the recorded apps, and those the books hold but never recorded (empty books' apps, a
        # sender; the setup records them), in one order: a migration may use the tables of either.
        held = backup_reflect.classify(migrate.applied_revisions(conn)).plugins
        for name in plugins.migration_order({*rows, *held} - set(missing)):
            if plugins.REGISTRY.plugins[name].migrations is not None:
                migrate.upgrade_plugin(conn, name)
        for name in missing:  # in migration order: branch, then its record, switched off
            p = plugins.REGISTRY.plugins[name]
            if p.migrations is not None:
                migrate.upgrade_plugin(conn, name)
            plugins.record_disabled(conn, p)
        for name, r in sorted(rows.items()):
            p = plugins.REGISTRY.plugins[name]
            now = (p.version, p.manifest.digest(), p.artifact_digest, p.manifest.after_core_revision)
            if (r["version"], r["manifest_digest"], r["artifact_digest"], r["after_core_revision"]) != now:
                if p.manifest.publisher != PUBLISHER:
                    if plugins._usable_approval(
                            p, admission.read_approvals(conn), db_mod.demo_from_birth(conn)) is None:
                        raise plugins.BooksRefused(
                            f"The app {name} files changed, and these books hold no approval for the exact "
                            "files. Nothing was changed.")
                _reconcile_roles(conn, p)
                conn.execute(sa_update(m.plugin_install).where(m.plugin_install.c.name == name).values(
                    version=now[0], manifest_digest=now[1], artifact_digest=now[2],
                    after_core_revision=now[3]))
        grants.apply_grants(conn, runtime_role)
        detail = {"from_core": from_core, "to_core": to_core,
                  "plugins": {n: [befores[n], afters[n]] for n in sorted(befores)}}
        company_ids = [r for (r,) in conn.execute(
            select(m.company.c.id).order_by(m.company.c.id)).all()]
        books_id = db_mod.books_id(conn) if company_ids else None  # empty books have no identity yet
        for cid in company_ids:
            ctx = common_mod.company_ctx(conn, company_id=cid)
            common_mod.audit(ctx, "update_books", "books", books_id, detail=detail)
        migrated = backup_reflect.classify(migrate.applied_revisions(conn))
        core_chain, plugin_chains = backup_reflect.chains()
        if migrated.core != core_chain[0]:
            raise RuntimeError("the update did not bring the books to this engine's core head")
        for name in sorted(befores):
            if migrated.plugins.get(name) != afters[name]:
                raise RuntimeError(f"the update did not bring the {name} app to its head")
        plugins.check_books(conn)
        return {"updated": True, "core": [from_core, to_core],
                "plugins": {n: [befores[n], afters[n]] for n in sorted(befores)}}


def _reconcile_roles(conn: Connection, p) -> None:
    """Replace obsolete role declarations before recording the digest, unless an account still holds one."""
    from .models import account, account_role
    from .plugins import BooksRefused, _record_roles

    declared = {decl.name: (decl.root, decl.side) for decl in p.manifest.account_roles}
    previous = select(account_role).where(account_role.c.owner == p.name).order_by(account_role.c.name)
    for row in conn.execute(previous).mappings():
        if declared.get(row["name"]) == (row["root_type"], row["normal_side"]):
            continue
        holder = conn.execute(select(account.c.number, account.c.name).where(
            account.c.account_type == row["name"]).order_by(account.c.number).limit(1)).first()
        if holder is not None:
            raise BooksRefused(f"The {p.name} app changes or drops the account role {row['name']}, which account "
                              f"{holder.number} {holder.name} holds. Move that account to another role first.")
        conn.execute(account_role.delete().where(account_role.c.name == row["name"]))
    _record_roles(conn, p)


def _sqlite_path_from_url(url: str) -> Path:
    """The books file a SQLite URL names."""
    from sqlalchemy.engine import make_url

    return Path(make_url(url).database)


def _temp_path(live: Path) -> Path:
    return live.with_name(live.name + ".rebuild")


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _remove_sidecars(path: Path) -> None:
    """The -wal and -shm files of one books file name, if they are there."""
    for suffix in ("-wal", "-shm"):
        try:
            path.with_name(path.name + suffix).unlink()
        except FileNotFoundError:
            pass


def _remove_sqlite_file(path: Path) -> None:
    """One books file and its side files, if they are there."""
    _remove_sidecars(path)
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def _complete_swap(live: Path) -> None:
    """Finish a swap an interrupted update left between its two renames.

    The live file went to its .prev name and the temp file never landed:
    the .prev file becomes the live file again. A live file with no table
    counts as absent. Only these books' own .prev is looked at, and it is
    held alone, so a swap still running elsewhere refuses. Runs before the
    engine opens the books.
    """
    from . import dialect

    prev = dialect.previous_books_path(live)
    if not prev.exists() or dialect.file_holds_tables(live):
        return
    with dialect.books_held_alone(prev) as held:
        dialect.empty_write_ahead_log(held)
        _remove_sqlite_file(live)
        os.rename(prev, live)
        _fsync_dir(live.parent)
    _remove_sidecars(prev)


def _refuse_unknown_shape(conn: Connection) -> None:
    """Refuse books holding a table or column this engine does not know: a rebuild would drop it."""
    from .db import metadata

    insp = inspect(conn)
    unknown = []
    for name in sorted(insp.get_table_names()):
        if name == "alembic_version":
            continue
        table = metadata.tables.get(name)
        if table is None:
            unknown.append(name)
            continue
        unknown += [f"{name}.{c['name']}" for c in insp.get_columns(name) if c["name"] not in table.c]
    if unknown:
        raise RuntimeError("These books hold data this engine does not know, which an update would lose: "
                           f"{', '.join(unknown[:5])}. Nothing was changed.")


def _dump_present(conn: Connection, table) -> list[str]:
    """Backup lines for one table as this file holds it: only its own columns.

    Old books may lack a column this engine reads. Those columns take
    their defaults in the rebuilt file, so they are not dumped here.
    """
    from . import backup as backup_mod

    present = {c["name"] for c in inspect(conn).get_columns(table.name)}
    cols = [c for c in table.columns if c.name in present]
    rows = [{c.name: backup_mod._encode(row[c.name], c.type) for c in cols}
            for row in conn.execute(select(*cols)).mappings()]
    return [json.dumps(r, separators=(",", ":"), ensure_ascii=False)
            for r in backup_mod._restore_order(table, rows)]


def _export_backup(conn: Connection, live: Path) -> Path:
    """The JSON backup in a dated folder beside the books file, from this snapshot.

    The format is the backup format: one JSON object per row in
    tables/*.jsonl, a MANIFEST.json with row counts and hashes. The
    caller holds the write lock, so the dump cannot tear. Stored file
    bytes are not copied here: they stay in the file folder, which an
    update does not change.
    """
    from datetime import datetime, timezone
    from importlib.metadata import version as pkg_version

    from . import backup as backup_mod
    from .db import metadata
    from .migrate import applied_core_revision
    from .plugins import load_plugins

    load_plugins()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    folder = live.parent / f"{live.stem}-backup-{stamp}"
    count = 2
    while folder.exists():
        folder = live.parent / f"{live.stem}-backup-{stamp}-{count}"
        count += 1
    present = set(inspect(conn).get_table_names())
    tables = [t for t in metadata.sorted_tables if t.name in present]
    dumps: dict[str, list[str]] = {}
    if "alembic_version" in present:
        dumps["alembic_version"] = backup_mod._dump(conn, backup_mod.VERSION_TABLE)
    for table in tables:
        dumps[table.name] = _dump_present(conn, table)
    (folder / "tables").mkdir(parents=True)
    os.chmod(folder, 0o700)
    os.chmod(folder / "tables", 0o700)
    by_name = {t.name: t for t in tables}
    manifest = {
        "format": backup_mod.FORMAT, "engine_version": pkg_version("erpclaw-core"),
        "core_revision": applied_core_revision(conn) if "alembic_version" in present else None,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "encrypted": False, "note": backup_mod.NOTE,
        "plugins": [json.loads(line) for line in dumps.get("plugin_install", [])],
        "ownership": [json.loads(line)["mark"] for line in dumps.get("erpclaw_books", [])],
        "books_id": next((json.loads(line)["books_id"]
                          for line in dumps.get("books_identity", [])), None),
        "files": [],
        "tables": {name: {"owner": by_name[name].info.get("owner") if name in by_name else "core",
                          "rows": len(lines), "sha256": backup_mod._sha(lines)}
                   for name, lines in dumps.items()},
    }
    for name, lines in dumps.items():
        f = folder / "tables" / f"{name}.jsonl"
        f.write_text("\n".join(lines) + ("\n" if lines else ""))
        os.chmod(f, 0o600)
    m = folder / "MANIFEST.json"
    m.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    os.chmod(m, 0o600)
    return folder


def _read_backup_dump(folder: Path) -> dict[str, list[dict]]:
    """A rebuild backup's rows by table, parsed from its JSON lines."""
    rows: dict[str, list[dict]] = {}
    for f in sorted((folder / "tables").glob("*.jsonl")):
        rows[f.stem] = [json.loads(line) for line in f.read_text().splitlines() if line]
    return rows


def _copy_rows(conn: Connection, old: Connection) -> None:
    """Copy every row from the old file into this new-head file, by column name.

    Tables and columns the old file holds are copied. Columns only the
    new head holds take their defaults. Currency and account-role rows
    the build seeded stay seeded: old rows fill in what is missing.
    Foreign keys defer to the commit, then a full check runs here.
    """
    from .db import metadata

    insp = inspect(old)
    old_names = set(insp.get_table_names())
    conn.exec_driver_sql("PRAGMA defer_foreign_keys=ON")
    for table in metadata.sorted_tables:
        if table.name in ("alembic_version", "books_identity") or table.name not in old_names:
            continue
        present = {c["name"] for c in insp.get_columns(table.name)}
        cols = [c for c in table.columns if c.name in present]
        if not cols:
            continue
        rows = [dict(r) for r in old.execute(select(*cols)).mappings()]
        if not rows:
            continue
        stmt = table.insert()
        if table.name in ("currency", "account_role", "erpclaw_books"):
            stmt = stmt.prefix_with("OR IGNORE")
        conn.execute(stmt, rows)
    if "books_identity" in old_names:
        table = metadata.tables["books_identity"]
        present = {c["name"] for c in insp.get_columns(table.name)}
        cols = [c for c in table.columns if c.name in present]
        rows = [dict(r) for r in old.execute(select(*cols)).mappings()]
        if rows:
            # The books keep their identity: the build minted one, the old books own theirs.
            conn.execute(table.delete())
            conn.execute(table.insert(), rows)
    bad = conn.execute(text("PRAGMA foreign_key_check")).all()
    if bad:
        raise RuntimeError("the rebuilt books fail the foreign key check")


def _between(ordered_newest_first: list[str], before, after) -> list[str]:
    """The revisions after `before` up to the head, oldest first.

    `before` is None when the books hold no revision of the branch:
    the whole branch, oldest first. The head revision runs last.
    """
    if before == after:
        return []
    if before is None or before not in ordered_newest_first:
        return list(reversed(ordered_newest_first))
    return list(reversed(ordered_newest_first[:ordered_newest_first.index(before)]))


def _run_between_backfills(conn: Connection, plan: dict) -> set[tuple[str, str]]:
    """Run the registered backfills for the revisions this rebuild crosses: core's, then
    each app's, each chain oldest first.

    Returns the (table, column) pairs they may change. Revisions with
    no registered backfill change schema only, and run nothing.
    """
    from . import backfills, migrate, plugins

    crossed = _between(migrate.core_revisions(), plan["from_core"], plan["to_core"])
    for name, before in plan["befores"].items():
        p = plugins.REGISTRY.plugins[name]
        if p.migrations is None:
            continue
        order = [sc.revision for sc in migrate.branch_scripts(p.migrations)]
        crossed += _between(order, before, plan["afters"][name])
    registered = backfills.in_run_order(crossed)
    backfills.run_backfills(conn, registered)
    return backfills.allowed_columns(registered)


def _refresh_records(conn: Connection, plan: dict) -> None:
    """The install records and the audit row, in the new file, as the PG path does.

    Grants do not exist on SQLite and are skipped.
    """
    from . import common as common_mod, db as db_mod, plugins, models as m

    rows = plan["rows"]
    for name, r in sorted(rows.items()):
        p = plugins.REGISTRY.plugins[name]
        now = (p.version, p.manifest.digest(), p.artifact_digest, p.manifest.after_core_revision)
        if (r["version"], r["manifest_digest"], r["artifact_digest"], r["after_core_revision"]) != now:
            _reconcile_roles(conn, p)
            conn.execute(sa_update(m.plugin_install).where(m.plugin_install.c.name == name).values(
                version=now[0], manifest_digest=now[1], artifact_digest=now[2],
                after_core_revision=now[3]))
    have = set(conn.execute(select(m.plugin_install.c.name)).scalars())
    for name in plan["missing"]:
        if name not in have:
            plugins.record_disabled(conn, plugins.REGISTRY.plugins[name])
    detail = {"from_core": plan["from_core"], "to_core": plan["to_core"],
              "plugins": {n: [plan["befores"][n], plan["afters"][n]] for n in sorted(plan["befores"])}}
    company_ids = [r for (r,) in conn.execute(
        select(m.company.c.id).order_by(m.company.c.id)).all()]
    books_id = db_mod.books_id(conn) if company_ids else None
    for cid in company_ids:
        ctx = common_mod.company_ctx(conn, company_id=cid)
        common_mod.audit(ctx, "update_books", "books", books_id, detail=detail)


def _diff_backup(old_files: dict, new_files: dict, allowed: set, missing: list[str]) -> None:
    """Refuse when the rebuilt rows differ from the backup outside the allowed changes.

    Allowed: columns a registered backfill lists, the install-record
    refresh, added audit rows, and added records for plugins the books
    never had. Head stamps, currency seeds and core role seeds are
    written by the build itself and do not compare. Columns only the
    new head holds take defaults and do not compare either.
    """
    from .db import metadata

    problems: list[str] = []
    for name, old_rows in old_files.items():
        if name in ("alembic_version", "currency", "account_role"):
            continue
        table = metadata.tables.get(name)
        if table is None:
            problems.append(f"{name} is not a known table")
            continue
        pk = [c.name for c in table.primary_key.columns]
        if not pk and old_rows:
            pk = [next(iter(old_rows[0]))]
        key = lambda r: tuple(r.get(c) for c in pk)  # noqa: E731
        before = {key(r): r for r in old_rows}
        after = {key(r): r for r in new_files.get(name, [])}
        added = set(after) - set(before)
        removed = set(before) - set(after)
        if name == "plugin_install":
            stray = [k for k in sorted(added, key=str) if k[0] not in set(missing)]
            if stray:
                problems.append(f"{name} gained rows it should not have")
            if removed:
                problems.append(f"{name} lost rows")
        elif name == "audit_log":
            if removed:
                problems.append(f"{name} lost rows")
        else:
            if added:
                problems.append(f"{name} gained rows")
            if removed:
                problems.append(f"{name} lost rows")
        for k in sorted(set(before) & set(after), key=str):
            for col, old_value in before[k].items():
                if col in pk:
                    continue
                if after[k].get(col) != old_value and (name, col) not in allowed:
                    problems.append(f"{name} row {k} changed in {col}")
                    break
    if problems:
        raise RuntimeError("the rebuilt books differ from the backup outside the allowed changes: "
                           + "; ".join(sorted(set(problems))[:5]))


def _prove_rebuild(tmp: Path, backup_dir: Path, allowed: set, missing: list[str]) -> None:
    """Prove the temp file: row diff, ledger integrity, and the books check."""
    from . import backup as backup_mod, db as db_mod, plugins
    from .db import metadata
    from .plugins import load_plugins

    load_plugins()
    old_files = _read_backup_dump(backup_dir)
    refresh = {("plugin_install", c) for c in
               ("version", "manifest_digest", "artifact_digest", "after_core_revision")}
    tmp_engine = db_mod.make_engine("sqlite:///" + str(tmp))
    try:
        with db_mod.read_only(tmp_engine) as conn:
            new_files = {t.name: [json.loads(line) for line in backup_mod._dump(conn, t)]
                         for t in metadata.sorted_tables}
            _diff_backup(old_files, new_files, set(allowed) | refresh, missing)
            backup_mod._integrity(conn)
            plugins.check_books(conn)
    finally:
        tmp_engine.dispose()


def _rebuild_into(old: Connection, tmp: Path, plan: dict) -> set[tuple[str, str]]:
    """Build the temp file at this head, load it, backfill it, refresh its records.

    Returns the backfill-allowed columns. `old` is the connection that
    holds the live books alone, through this, the proof and the swap.
    The temp file's log is emptied into it last, with a checked result:
    the proof then reads the file that takes the books' name, and the
    swap drops a log that holds nothing.
    """
    from . import db as db_mod, dialect, migrate, plugins

    _remove_sqlite_file(tmp)
    tmp_engine = db_mod.make_engine("sqlite:///" + str(tmp), create=True)
    try:
        db_mod.create_all(tmp_engine)
        with tmp_engine.begin() as conn:
            for name in plugins.REGISTRY.order:
                if plugins.REGISTRY.plugins[name].migrations is not None:
                    migrate.upgrade_plugin(conn, name)
            _copy_rows(conn, old)
            allowed = _run_between_backfills(conn, plan)
            _refresh_records(conn, plan)
        dialect.empty_write_ahead_log(tmp_engine)
        return allowed
    finally:
        tmp_engine.dispose()


def _update_sqlite(engine: Engine) -> dict:
    """Bring SQLite books up to this engine by rebuild, in nine steps.

    Preflight on a read connection. Take the books file alone, refusing
    when any other connection has it open, and hold it through the rest.
    Take the dated JSON backup. Build the temp file at this head, load its
    rows, run the backfills for the revisions crossed, refresh its install
    records, empty its log into it, and prove it against the backup. Only then swap: the old
    file's log is emptied into it, it becomes .prev and the temp file
    takes its name. The books keep the owner's file mode, or a stricter
    one. Any failure before the swap deletes the temp file, keeps the
    backup, and changes nothing else. Running the command again after a
    stop between the renames finishes the swap first (see
    `_complete_swap`, called from `main`).
    """
    from . import db as db_mod, dialect

    live = _sqlite_path_from_url(str(engine.url))
    tmp = _temp_path(live)
    prev = dialect.previous_books_path(live)
    with db_mod.read_only(engine) as conn:
        plan = _preflight(conn)
    if not plan["pending"] and plan["match"]:
        return {"updated": False}
    engine.dispose()  # this process's own idle connections
    with dialect.books_held_alone(live) as held:
        backup_dir: Path | None = None
        try:
            with held.begin() as conn:
                plan = _preflight(conn)
                if not plan["pending"] and plan["match"]:
                    return {"updated": False}
                _refuse_unknown_shape(conn)
                backup_dir = _export_backup(conn, live)
                allowed = _rebuild_into(conn, tmp, plan)
                _prove_rebuild(tmp, backup_dir, allowed, plan["missing"])
            dialect.empty_write_ahead_log(held)
        except Exception as exc:
            _remove_sqlite_file(tmp)
            if backup_dir is None:
                raise
            raise RuntimeError(f"{exc} Backup kept at {backup_dir}.") from None
        mode = stat.S_IMODE(os.stat(live).st_mode) & 0o600
        os.chmod(tmp, mode)
        os.chmod(live, mode)
        _remove_sqlite_file(prev)
        _remove_sidecars(tmp)
        os.rename(live, prev)
        _fsync_dir(live.parent)
        _remove_sidecars(live)  # before the new file takes the name, never after
        os.rename(tmp, live)
        _fsync_dir(live.parent)
    return {"updated": True, "core": [plan["from_core"], plan["to_core"]],
            "plugins": {n: [plan["befores"][n], plan["afters"][n]] for n in sorted(plan["befores"])},
            "backup": str(backup_dir), "previous": str(prev)}


def main(argv: list[str] | None = None) -> int:
    """Run the owner update: no argument updates, --help prints the usage."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ["--help"]:
        print(USAGE)
        return 0
    apps_dir = None
    if len(args) == 2 and args[0] == "--apps-dir" and args[1] and not args[1].startswith("-"):
        apps_dir = args[1]
    elif args:
        print(USAGE, file=sys.stderr)
        return 1
    from . import admission, db as db_mod, dialect
    from . import plugins as plugins_mod

    if apps_dir is not None:
        refusal = admission.outside_apps_refusal()
        if refusal is not None:
            print(_fail(refusal), file=sys.stderr)
            return 1
        admission.set_approved_root(Path(apps_dir))
    try:
        plugins_mod.load_plugins()
    except Exception as exc:  # noqa: BLE001
        print(_fail(str(exc) or "The books cannot be updated."), file=sys.stderr)
        return 1
    try:
        owner_address = db_mod.migration_url()
        role = db_mod.runtime_role()
    except Exception as exc:  # noqa: BLE001
        print(_fail(str(exc) or "The books cannot be updated."), file=sys.stderr)
        return 1
    try:
        if dialect.is_sqlite_url(owner_address):
            dialect.require_sqlite_url(owner_address)
            _complete_swap(_sqlite_path_from_url(owner_address))
        engine = db_mod.make_engine(owner_address)
    except Exception as exc:  # noqa: BLE001
        print(_fail(str(exc) or "The books cannot be updated."), file=sys.stderr)
        try:
            engine.dispose()  # type: ignore[possibly-unbound]
        except Exception:  # noqa: BLE001
            pass
        return 1
    try:
        try:
            result = update(engine, role)
        except Exception as exc:  # noqa: BLE001
            print(_fail(str(exc) or "The books cannot be updated."), file=sys.stderr)
            return 1
    finally:
        try:
            engine.dispose()
        except Exception:  # noqa: BLE001
            pass
    if not result.get("updated"):
        print("Books are already up to date.")
        return 0
    before, after = result["core"]
    print(f"Books are now up to date: core {before} to {after}.")
    if result.get("backup"):
        print(f"Backup kept at {result['backup']}.")
        print(f"Previous books kept at {result['previous']}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

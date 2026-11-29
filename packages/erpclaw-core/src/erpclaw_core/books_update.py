"""Bring existing books up to the installed engine.

Owner command only, no card. Run `erpclaw-books-update` as the owner to bring
books whose plugin version, manifest or code differs from the recorded state
up to this engine: core migrations to head, then each recorded plugin's branch
to head in dependency order, then each loaded plugin the books never recorded
(switched off, its branch to head first), then the install records to the new
version and digests, then the runtime grants, then one audit row per company.
One transaction as the owner login; any failure rolls everything back and
changes nothing.

Precondition: stop the books server and every writer before updating; the
command serializes with installs, not with a live old server.
"""
from __future__ import annotations

import re
import sys

from sqlalchemy import inspect, select, text, update as sa_update
from sqlalchemy.engine import Connection, Engine

OWNER_ONLY = True

UPDATE_LOCK_KEY = 7_303_615_202

NEWER = "These books are newer than this engine. Update the engine first. Nothing was changed."
NO_CORE = "These books have no core migration history; they cannot be updated automatically. Nothing was changed."

USAGE = """usage: erpclaw-books-update [--help]

Bring these books up to the installed engine: core migrations to head, then
each recorded plugin's branch to head in dependency order, then the install
records to the new version and digests, then the runtime grants, then one
audit row per company. One transaction as the owner; any failure rolls back.

Precondition: stop the books server and every writer before updating; the
command serializes with installs, not with a live old server."""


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
    """Loaded plugins the books never recorded, in dependency order, except a real mail sender.

    A mail connector that sends for real is the owner's choice, installed by them: the
    company install leaves it unrecorded (setup._install_plugins), and so does the update.
    Every other missing plugin is recorded switched off by the update, so a card can
    switch it on; without a record the tool list would offer a name the card refuses.
    Books with no record have had no company setup: they are left to it, which installs
    the plugins as in a fresh install, so empty rows give no missing plugins.
    """
    from .plugins import REGISTRY

    if not rows:
        return []
    return [n for n in REGISTRY.order if n != "core" and n not in rows
            and "send_message" not in REGISTRY.plugins[n].slots]


def _preflight(conn: Connection) -> dict:
    """Refuse missing, unknowable or newer books; else the pending work.

    Returns the core revisions before and after, each recorded plugin's branch
    revision before and after (plugins with a branch only), the loaded plugins
    the books never recorded (their before is None), whether every record
    matches, and whether anything is pending. Raises BooksRefused before any
    write.
    """
    from . import migrate
    from .plugins import REGISTRY, BooksRefused, _branch_ids

    from packaging.version import InvalidVersion, Version

    from . import models as m

    rows = {r["name"]: dict(r) for r in conn.execute(select(m.plugin_install)).mappings()} \
        if inspect(conn).has_table("plugin_install") else {}
    for name in sorted(rows):
        if name not in REGISTRY.plugins:
            raise BooksRefused(
                f"These books use the plugin {name} {rows[name]['version']}, "
                "which this engine does not have.")
    present = set(inspect(conn).get_table_names())
    applied = migrate.applied_revisions(conn)
    for name in sorted(REGISTRY.plugins):
        p = REGISTRY.plugins[name]
        if p.migrations is not None and present & set(p.manifest.owned_tables) \
                and not applied & _branch_ids(p.migrations):
            raise BooksRefused(
                f"These books have tables for plugin {name}, but their migration history for that "
                "plugin is missing. An update for existing books is not available yet. "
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
                f"The books' {name} plugin record has no version ERPClaw writes. "
                "Nothing was changed.") from None
        if newer:
            raise BooksRefused(NEWER)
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
    core to head, each recorded plugin's branch to head in dependency order,
    each loaded plugin the books never recorded (its branch to head, then its
    record switched off), the install records to the running version and
    digests, the runtime grants, and one audit row per company; then verifies
    the heads and that the books open. Any failure rolls everything back.
    """
    from . import backup_reflect, grants, migrate, plugins
    from . import common as common_mod
    from . import db as db_mod
    from . import models as m

    with db_mod.read_only(engine) as conn:
        plan = _preflight(conn)
    if not plan["pending"] and plan["match"]:
        return {"updated": False}
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": UPDATE_LOCK_KEY})
        plugins._lock_install_chains(conn)
        plan = _preflight(conn)
        if not plan["pending"] and plan["match"]:
            return {"updated": False}
        from_core, to_core = plan["from_core"], plan["to_core"]
        befores, afters, rows = plan["befores"], plan["afters"], plan["rows"]
        missing = plan["missing"]
        migrate.upgrade(conn)
        for name in plugins.REGISTRY.order:
            if name in rows and plugins.REGISTRY.plugins[name].migrations is not None:
                migrate.upgrade_plugin(conn, name)
        held = backup_reflect.classify(migrate.applied_revisions(conn)).plugins
        for name in plugins.REGISTRY.order:  # branches the books hold but never recorded (empty books'
            if name in held and name not in rows and name not in missing:  # plugins, a sender): to head,
                if plugins.REGISTRY.plugins[name].migrations is not None:  # unrecorded; the setup records them
                    migrate.upgrade_plugin(conn, name)
        for name in missing:  # in dependency order, as new books record them: branch, then off
            p = plugins.REGISTRY.plugins[name]
            if p.migrations is not None:
                migrate.upgrade_plugin(conn, name)
            plugins.record_disabled(conn, p)
        for name, r in sorted(rows.items()):
            p = plugins.REGISTRY.plugins[name]
            now = (p.version, p.manifest.digest(), p.artifact_digest, p.manifest.after_core_revision)
            if (r["version"], r["manifest_digest"], r["artifact_digest"], r["after_core_revision"]) != now:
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
                raise RuntimeError(f"the update did not bring the {name} plugin to its head")
        plugins.check_books(conn)
        return {"updated": True, "core": [from_core, to_core],
                "plugins": {n: [befores[n], afters[n]] for n in sorted(befores)}}


def main(argv: list[str] | None = None) -> int:
    """Run the owner update: no argument updates, --help prints the usage."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ["--help"]:
        print(USAGE)
        return 0
    if args:
        print(USAGE, file=sys.stderr)
        return 1
    from . import db as db_mod
    from . import plugins as plugins_mod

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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Run the Alembic migrations on a connection.

Core's revisions carry the branch label `core`. Each plugin with tables ships
its own branch in its package (`migrations/versions/`), labelled with its
name, with its own base and no `depends_on`:
`alembic_version` holds one row per head, core's and one per installed
plugin. The order (a plugin after its core revision) is the
engine's check against the books, not Alembic's.

On SQLite there is no migration history to replay. `upgrade` builds
the head shape from the models through the dialect builder, stamps
the same heads, and seeds the currency rows. A named old revision
refuses before any write. `upgrade_plugin` builds that plugin's
tables the same way. PostgreSQL runs the migrations as today.
"""
from __future__ import annotations

import os
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

CORE_VERSIONS = Path(__file__).with_name("migrations") / "versions"

# Tables the core revisions own. Every revision declares its data class
# (schema, backfill or destructive); revisions that hold books never downgrade.
CORE_TABLES = ("currency", "company", "fiscal_year", "fiscal_period", "account", "party",
               "posting_chain_head", "posting", "ledger_entry", "dimension_set", "fiscal_year_close",
               "system_of_record", "external_ref", "account_map", "sync_payload", "sync_journal",
               # revision 0004: the tables create_all still made until then
               "erpclaw_books", "plugin_install", "number_series", "audit_log", "approval",
               "outbox", "item",  # (0004 also made operation; 0005 replaces it with operation_outcome)
               # revision 0005: principals, the rebuilt card, outcomes (operation is dropped there)
               "principal", "principal_grant", "operation_outcome",
               # revision 0006: the books' identity
               "books_identity",
               # revision 0007: the conversation fence
               "conversation_fence",
               # revision 0009: a message's attempts and attachments
               "outbox_attempt", "outbox_attachment",
               # revision 0010: the file store
               "file_object",
               # revision 0015: supplier payables
               "supplier_payable", "supplier_payment", "supplier_payment_allocation",
               # revision 0016: principal sign-in and session history
               "principal_sign_in", "principal_session",
               # revision 0017: hosted model consent
               "hosted_books_consent",
               # revision 0019: customer opening receivables
               "customer_opening_receivable",
               # revision 0031: tag kinds and values
               "dimension_type", "dimension_value",
               # revision 0036: held uploads and document attachments
               "upload", "attachment",
               # the 3.x core-schema revision: account roles as data, units of measure
               "account_role", "uom",
               # revision 0044: the feedback switch and the saved feedback
               "feedback_consent", "feedback_answer",
               # revision 0045: the owner's posting limit
               "policy_limit",
               # revision 0050: one person's approval of an outside app's exact files
               "app_approval",
               # revision 0051: the answer about the earlier books, and what it says of each old item
               "earlier_books", "earlier_books_item")


def config(connection: Connection | None = None, *, plugins: bool = True,
           locations: list[Path] | None = None) -> Config:
    """Core's revisions, plus every loaded plugin's branch unless `plugins` is false
    (or exactly `locations`)."""
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).with_name("migrations")))
    if locations is None:
        locations = [CORE_VERSIONS]
        if plugins:
            from .plugins import REGISTRY

            locations += [p.migrations for p in REGISTRY.plugins.values() if p.migrations]
    cfg.set_main_option("path_separator", "os")
    cfg.set_main_option("version_locations", os.pathsep.join(str(x) for x in locations))
    if connection is not None:
        cfg.attributes["connection"] = connection
    return cfg


def _owner_tables(owner: str) -> list:
    """The shared metadata tables that carry this owner mark."""
    from .db import metadata

    return [table for table in metadata.tables.values() if table.info.get("owner") == owner]


def _branch_head(versions: Path) -> str:
    """The one head revision of a plugin branch. Anything else is a fault."""
    heads = [script.revision for script in branch_scripts(versions) if script.is_head]
    if len(heads) != 1:
        raise RuntimeError(f"app branch {versions} has {len(heads)} heads, expected one")
    return heads[0]


def upgrade(connection: Connection, revision: str = "core@head") -> None:
    """Core to its head on the caller's transaction.

    On SQLite only the head build has meaning. Any other revision
    refuses before any write, with the plain words. On PostgreSQL the
    core migrations run as today.
    """
    from . import dialect

    if dialect.is_sqlite(connection):
        if revision != "core@head":
            from .dialect import SQLITE_OLD_REVISION_MESSAGE, SqliteRefused

            raise SqliteRefused(SQLITE_OLD_REVISION_MESSAGE)
        from . import models  # noqa: F401  (models registers core's tables)

        dialect.create_sqlite_schema(connection, _owner_tables("core"), heads=[core_head()])
        dialect.seed_currency_rows(connection)
        dialect.seed_core_roles(connection)
        return
    command.upgrade(config(connection), revision)


def upgrade_plugin(connection: Connection, name: str) -> None:
    """The plugin's branch to its head, on the caller's transaction (install).

    On SQLite the builder builds the plugin's tables and stamps its
    head only. On PostgreSQL the plugin's migrations run as today.
    """
    from . import dialect

    if dialect.is_sqlite(connection):
        from .plugins import REGISTRY, load_plugins

        load_plugins()
        plugin = REGISTRY.plugins.get(name)
        if plugin is None:
            raise KeyError(name)
        if plugin.migrations is None:
            return
        dialect.create_sqlite_schema(connection, _owner_tables(name), heads=[_branch_head(plugin.migrations)])
        return
    command.upgrade(config(connection), f"{name}@head")


def core_revisions() -> list[str]:
    """Core's revisions, newest first."""
    return [r.revision for r in ScriptDirectory.from_config(config(plugins=False)).walk_revisions()]


def core_head() -> str:
    return core_revisions()[0]


def branch_scripts(versions: Path) -> list:
    """The revisions in one plugin's versions folder, as Alembic reads them."""
    return list(ScriptDirectory.from_config(config(locations=[versions])).walk_revisions())


def applied_revisions(conn: Connection) -> set[str]:
    """The rows of these books' alembic_version: one per head."""
    if not inspect(conn).has_table("alembic_version"):
        return set()
    return set(conn.execute(text("SELECT version_num FROM alembic_version")).scalars())


def applied_core_revision(conn: Connection) -> str | None:
    core = set(core_revisions())
    rows = applied_revisions(conn) & core
    return next(iter(rows)) if len(rows) == 1 else None


def core_at_or_after(applied: str, wanted: str) -> bool:
    """True when `wanted` is `applied` or one of its ancestors in core's graph."""
    order = core_revisions()  # newest first; core's graph is linear
    return wanted in order and applied in order and order.index(applied) <= order.index(wanted)

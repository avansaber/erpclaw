"""Rows a restore makes the backup's own, written only by restore on its owner connection."""
from __future__ import annotations

from sqlalchemy import Table, or_, select
from sqlalchemy.engine import Connection

from .backup import BackupRefused, _decode, _rows

# The writes are called only by restore on its owner connection.
OWNER_ONLY = True


def restore_currency_rows(conn: Connection, table, gone: list[str], extra: list[dict]) -> None:
    """Make the replay's currency rows the backup's (from currency_rows_differ_by_book), before any row names one."""
    if gone:
        conn.execute(table.delete().where(table.c.code.in_(gone)))
    if extra:
        conn.execute(table.insert(), [{c.name: _decode(row[c.name], c.type) for c in table.columns} for row in extra])


def restore_account_roles(conn: Connection, table: Table, files: dict[str, list[str]], replayed: list[str]) -> None:
    """Keep migration seeds exact and restore only roles declared with the backed-up owner, root and side."""
    from .plugins import REGISTRY

    rows = _rows(files["account_role"])
    if any(not isinstance(row, dict) or not isinstance(row.get("name"), str) for row in rows):
        raise BackupRefused("the backup has an invalid account_role row")
    core = [row for row in rows if row.get("owner") == "core"]
    if core != _rows(replayed):
        raise BackupRefused("the backup's core account_role rows differ from the migration seeds")
    app_rows = [row for row in rows if row.get("owner") != "core"]
    declared = {role.name: dict(name=role.name, owner=p.name, root_type=role.root, normal_side=role.side)
                for p in REGISTRY.plugins.values() for role in p.manifest.account_roles}
    present = {row["name"] for row in app_rows}
    if len(present) != len(app_rows) or any(row != declared.get(row["name"]) for row in app_rows):
        raise BackupRefused("the backup's account_role rows differ from their app declarations")
    # An older manifest can predate a role. Its update records the new declaration after the replay.
    for record in _rows(files["plugin_install"]):
        plugin = REGISTRY.plugins[record["name"]]
        roles = plugin.manifest.account_roles
        if roles and plugin.name != "core" and record["manifest_digest"] == plugin.manifest.digest():
            if any(role.name not in present for role in roles):
                raise BackupRefused("the backup is missing a declared account_role row")
    if app_rows:
        conn.execute(table.insert(), app_rows)


def check_account_roles(conn: Connection, account: Table, role: Table) -> None:
    """Check the root and side fixed by the restored declarations, including app roles."""
    bad = conn.execute(select(account.c.number).join(role, role.c.name == account.c.account_type).where(
        role.c.root_type.is_not(None),
        or_(role.c.root_type != account.c.root_type, role.c.normal_side != account.c.normal_side),
    ).order_by(account.c.number).limit(1)).scalar_one_or_none()
    if bad is not None:
        raise BackupRefused(f"the backup's account {bad} does not have the root and side its account role fixes")

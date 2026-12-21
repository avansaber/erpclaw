"""Shared Python backfills, keyed by migration revision.

Schema alone loses computed values. A data backfill therefore gets
one Python function here, written with ORM queries. The function is
edition-neutral. It never runs inside a PostgreSQL migration body.

A backfill runs in two places only: the SQLite rebuild, for the
revisions between the backup heads and the new heads; and a restore
to a newer head than the backup, on either edition. The rebuild
allows changed values only in the columns an entry lists here. Any
other drift fails the upgrade before the swap.

A change that adds a data backfill has three parts, made together: the
PostgreSQL migration, the model change, and one entry here. A change to
the schema only has the first two. The registry is empty.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Backfill:
    """One revision's backfill: its function, and the columns it may change.

    `columns` holds (table, column) pairs. `func` takes a connection
    and writes only those columns.
    """

    revision: str
    func: Callable
    columns: tuple[tuple[str, str], ...]


REGISTRY: dict[str, Backfill] = {}


def register(revision: str, func: Callable, columns) -> Backfill:
    """Add one entry. A second entry for one revision refuses loudly."""
    if not revision:
        raise ValueError("a backfill needs a revision")
    if revision in REGISTRY:
        raise ValueError(f"backfill for revision {revision} is already registered")
    pairs = tuple((str(table), str(column)) for table, column in columns)
    entry = Backfill(revision=revision, func=func, columns=pairs)
    REGISTRY[revision] = entry
    return entry


def backfills_for(revisions) -> list[Backfill]:
    """The entries for these revisions, in the order given. An unknown
    revision raises KeyError: the caller must not guess its backfill."""
    return [REGISTRY[revision] for revision in revisions]


def in_run_order(revisions) -> list[str]:
    """Those of `revisions` that have a registered backfill, in the order they run.

    Core's come first, then each app's, an app after the apps it depends
    on. Within a chain the oldest revision comes first, as its migration
    applied. The order of `revisions` itself does not matter. The file
    books update and both restores take their order from here.
    """
    from .backup_reflect import chains
    from .plugins import REGISTRY as apps

    core_chain, app_chains = chains()  # newest first
    order = list(reversed(core_chain))
    for name in apps.order:
        order += reversed(app_chains.get(name, []))
    return [revision for revision in order if revision in revisions and revision in REGISTRY]


def allowed_columns(revisions) -> set[tuple[str, str]]:
    """Every (table, column) pair these revisions' backfills may change."""
    allowed: set[tuple[str, str]] = set()
    for entry in backfills_for(revisions):
        allowed.update(entry.columns)
    return allowed


def run_backfills(conn, revisions) -> None:
    """Run each revision's function on this connection, in order."""
    for entry in backfills_for(revisions):
        entry.func(conn)

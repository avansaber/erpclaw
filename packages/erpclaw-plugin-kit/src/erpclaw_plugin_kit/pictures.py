"""Table pictures of a set of books, to compare before and after a card."""
from __future__ import annotations


def picture(engine) -> dict[str, list[str]]:
    """Every books table as `{table: sorted row texts}`."""
    from erpclaw_core import backup

    with engine.connect() as conn:
        return {t.name: sorted(backup._dump(conn, t)) for t in backup.books_tables(conn)}


def changed(before: dict[str, list[str]], after: dict[str, list[str]]) -> list[str]:
    """The tables whose rows differ, added and dropped tables included, sorted."""
    return sorted(n for n in set(before) | set(after) if before.get(n) != after.get(n))

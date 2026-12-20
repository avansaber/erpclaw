"""The export's areas and its own CSV builders: one header row plus one row per record.

Each builder returns its file name, its header and its rows as plain dicts;
money crosses as the database's exact spelling (SQL casts, like the journal
CSV) and `csv_text` quotes every row the way `/export` does.

The areas, their files and their builders come from the export files every
loaded plugin declares: areas by place, files by place inside an area. `AREAS`
and `AREA_FILES` are read-only views over those declarations, in the shape of
the tuple and the dict of area to file names they were.
"""
from __future__ import annotations

import csv
import io
from collections.abc import Callable, Mapping, Sequence
from datetime import date

from sqlalchemy import Text, cast, select

from erpclaw_core import journal_export, plugins
from erpclaw_core import models as m
from erpclaw_core.common import Ctx
from erpclaw_core.declarations import ExportFile
from erpclaw_core.journal_export import HEADER as JOURNAL_HEADER

CHART_HEADER = ("number", "name", "root", "role", "group", "parent", "frozen")
PARTY_HEADER = ("name", "email", "city")
ITEM_HEADER = ("name", "unit", "standard_rate", "kind")


def _declared() -> list[ExportFile]:
    """Every loaded app's export files, in loaded order."""
    return [ex for name in plugins.loaded_order() for ex in plugins.exports_of(name)]


def _ordered() -> tuple[tuple[str, ...], dict[str, tuple[str, ...]], dict[str, Callable]]:
    """The export's areas, their files and their builders: areas by place, files by place inside an area. An
    area's place is its first file's."""
    files = sorted(_declared(), key=lambda ex: (ex.place, ex.file))
    grouped: dict[str, list] = {}
    for ex in files:
        grouped.setdefault(ex.area, []).append(ex)
    areas = tuple(sorted(grouped, key=lambda area: (grouped[area][0].place, area)))
    return (areas, {area: tuple(ex.file for ex in grouped[area]) for area in areas},
            {ex.file: ex.build for ex in files})


class _AreaFiles(Mapping):
    """The export's areas and their files, rebuilt from every loaded plugin's declarations on every read."""

    def _current(self) -> dict[str, tuple[str, ...]]:
        return _ordered()[1]

    def __getitem__(self, area: str) -> tuple[str, ...]:
        return self._current()[area]

    def __iter__(self):
        return iter(self._current())

    def __len__(self) -> int:
        return len(self._current())

    def __repr__(self) -> str:
        return repr(self._current())


class _Areas(Sequence):
    """The export's areas in order, rebuilt from every loaded plugin's declarations on every read."""

    def _current(self) -> tuple[str, ...]:
        return _ordered()[0]

    def __getitem__(self, index):
        return self._current()[index]

    def __len__(self) -> int:
        return len(self._current())

    def __repr__(self) -> str:
        return repr(self._current())


class _FileBuilders(Mapping):
    """The export's file builders by file name, rebuilt from every loaded plugin's declarations on every read."""

    def _current(self) -> dict[str, Callable]:
        return _ordered()[2]

    def __getitem__(self, name: str) -> Callable:
        return self._current()[name]

    def __iter__(self):
        return iter(self._current())

    def __len__(self) -> int:
        return len(self._current())

    def __repr__(self) -> str:
        return repr(self._current())


AREA_FILES = _AreaFiles()
AREAS = _Areas()
FILE_BUILDERS = _FileBuilders()


def csv_text(header: tuple[str, ...], rows: list[dict]) -> str:
    """One CSV document: the header row, then one row per record, each cell quoted like `/export`."""
    record = io.StringIO(newline="")
    writer = csv.writer(record, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    out = io.StringIO(newline="")

    def write_row(values) -> None:
        record.seek(0)
        record.truncate()
        writer.writerow(values)
        out.write(record.getvalue()[:-2] + "\n")

    write_row(header)
    for row in rows:
        write_row([journal_export.cell(column, row[column]) for column in header])
    return out.getvalue()


def _chart(ctx: Ctx, lo: date, hi: date) -> tuple[tuple[str, ...], list[dict]]:
    rows = ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id).order_by(m.account.c.number)).mappings().all()
    numbers = {row["id"]: row["number"] for row in rows}
    return CHART_HEADER, [{
        "number": row["number"], "name": row["name"], "root": row["root_type"],
        "role": row["account_type"] or "", "group": "true" if row["is_group"] else "false",
        "parent": numbers.get(row["parent_id"], "") if row["parent_id"] else "",
        "frozen": "true" if row["frozen"] else "false"} for row in rows]


def _journal(ctx: Ctx, lo: date, hi: date) -> tuple[tuple[str, ...], list[dict]]:
    rows = ctx.conn.execute(journal_export.journal_query(ctx.company_id, lo, hi)).mappings().all()
    return JOURNAL_HEADER, [dict(row) for row in rows]


def _parties(ctx: Ctx, kind: str) -> list[dict]:
    rows = ctx.conn.execute(select(m.party.c.name, m.party.c.email, m.party.c.city).where(
        m.party.c.company_id == ctx.company_id, m.party.c.kind == kind
    ).order_by(m.party.c.name)).mappings().all()
    return [dict(row) for row in rows]


def _customers(ctx: Ctx, lo: date, hi: date) -> tuple[tuple[str, ...], list[dict]]:
    return PARTY_HEADER, _parties(ctx, "customer")


def _suppliers(ctx: Ctx, lo: date, hi: date) -> tuple[tuple[str, ...], list[dict]]:
    return PARTY_HEADER, _parties(ctx, "supplier")


def _items(ctx: Ctx, lo: date, hi: date) -> tuple[tuple[str, ...], list[dict]]:
    rows = ctx.conn.execute(select(
        m.item.c.name, m.item.c.unit, cast(m.item.c.standard_rate, Text).label("standard_rate"),
        m.item.c.kind).where(m.item.c.company_id == ctx.company_id
                             ).order_by(m.item.c.name)).mappings().all()
    return ITEM_HEADER, [dict(row) for row in rows]


def build_area(ctx: Ctx, area: str, lo: date, hi: date) -> list[tuple[str, tuple[str, ...], list[dict]]]:
    """One area's files as (name, header, rows), in the area's own file order."""
    return [(name, *FILE_BUILDERS[name](ctx, lo, hi)) for name in AREA_FILES[area]]

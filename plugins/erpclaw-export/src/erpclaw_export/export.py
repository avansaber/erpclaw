"""One read: all books data as a ZIP of CSV files on the books server.

The download itself is handled elsewhere; this action writes the ZIP under
`{data root}/exports/` and answers with its file name and row counts. Like
`/export`, it writes no books rows, so it needs no card.
"""
from __future__ import annotations

import io
import os
import zipfile
from datetime import date
from pathlib import Path

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import dialect, models as m, principals
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import Contract, Input, Result
from erpclaw_core.db import data_root
from erpclaw_core.setup import books_start

from .areas import AREAS, AREA_FILES, build_area, csv_text


class ExportBooksInput(Input):
    from_date: str | None = Field(
        default=None, description="The first date covered, YYYY-MM-DD. Defaults to the books start.")
    to_date: str | None = Field(
        default=None, description="The last date covered, YYYY-MM-DD. Defaults to today.")
    areas: list[str] | None = Field(
        default=None,
        description=("The areas that the owner named, as said. "
                     "The tool refuses an area that it does not have."))


def _caller(conn, actor: str) -> dict:
    if actor == principals.OWNER:
        return principals.owner(conn)
    row = conn.execute(select(m.principal).where(m.principal.c.name == actor)).mappings().first()
    if row is None:
        raise Refusal(f"There is no principal called {actor}.", "no_principal")
    return dict(row)


def _parse_date(value: str | None, default: date) -> date:
    if value is None:
        return default
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError
    except (TypeError, ValueError):
        raise Refusal("Give from_date and to_date as YYYY-MM-DD dates.", "bad_period") from None
    return parsed


def _checked_dates(ctx: Ctx, inp: ExportBooksInput) -> tuple[date, date]:
    lo = _parse_date(inp.from_date, books_start(ctx))
    hi = _parse_date(inp.to_date, ctx.today)
    if hi < lo:
        raise Refusal("The end date is before the start date.", "bad_period")
    return lo, hi


def _areas_hook(schema: dict) -> dict:
    """The tool schema the model sees: the areas the export has, as the enum of the `areas` items."""
    schema["properties"]["areas"]["items"]["enum"] = list(AREAS)
    return schema


def _checked_areas(inp: ExportBooksInput) -> list[str]:
    wanted = inp.areas or []
    if not wanted:
        return list(AREAS)
    for area in wanted:
        if area not in AREA_FILES:
            raise Refusal(f"ERPClaw has no export area called {area}.", "area_unknown",
                          options=list(AREAS),
                          choices=[{"label": name, "ref": name} for name in AREAS])
    return [area for area in AREAS if area in set(wanted)]


def _utc_stamp() -> str:
    return now().strftime("%H%M%S")


def _publish_bytes(path: Path, payload: bytes) -> None:
    """The bytes at `path`, mode 0600, never overwriting: `/export`'s temp-file-plus-link, for bytes."""
    if os.path.lexists(path):
        raise FileExistsError(str(path))
    temp = path.with_name(f".{path.name}.{new_id()}.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(payload)
            out.flush()
            os.fsync(out.fileno())
        os.link(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _publish_zip(directory: Path, stem: str, payload: bytes) -> str:
    """The payload's file name: the stem while it is free, else the stem with -2, -3, ... before `.zip`."""
    directory.mkdir(parents=True, exist_ok=True)
    n = 1
    while True:
        name = f"{stem}.zip" if n == 1 else f"{stem}-{n}.zip"
        try:
            _publish_bytes(directory / name, payload)
            return name
        except FileExistsError:
            n += 1


def _counted(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def run_export(ctx: Ctx, inp: ExportBooksInput) -> Result:
    # The door checks only `view` on reads, so this action checks `export` itself.
    caller = _caller(ctx.conn, ctx.actor)
    try:
        principals.require(ctx.conn, caller, ctx.company_id, "export")
    except Refusal as exc:
        if exc.code != "forbidden":
            raise
        raise Refusal("You may not export this company's data.", "forbidden") from None
    lo, hi = _checked_dates(ctx, inp)
    areas = _checked_areas(inp)
    built = []
    for area in areas:
        built.extend(build_area(ctx, area, lo, hi))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, header, rows in built:
            zf.writestr(name, csv_text(header, rows).encode("utf-8"))
    name = _publish_zip(data_root() / "exports", f"books-{lo.isoformat()}-to-{hi.isoformat()}-{_utc_stamp()}",
                        buf.getvalue())
    files = [{"name": built_name, "rows": len(rows)} for built_name, _, rows in built]
    total = sum(entry["rows"] for entry in files)
    wrote = f"Wrote {_counted(len(files), 'file')}, {_counted(total, 'row')}, to "
    if dialect.is_sqlite(ctx.conn):  # the one-file edition: the file is on this computer, so name where
        full = str(data_root() / "exports" / name)
        return Result(f"{wrote}{full}.", {"path": name, "full_path": full, "files": files, "total_rows": total})
    link = f"/exports/{name}"  # the other edition: the books server lists it on its exports page
    return Result(f"{wrote}{name}. Download it from the exports page of the books server: {link}",
                  {"path": name, "link": link, "files": files, "total_rows": total})


CONTRACT = Contract("export_books", "export", "read",
                    "Export all books data as a ZIP of CSV files on the books server, for the tax preparer.",
                    ExportBooksInput, run=run_export, amounts=(), schema_hook=_areas_hook)

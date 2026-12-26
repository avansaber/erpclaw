"""The move-in reads: the files held for the person, the header row of a held file, and the batches' status.

`movein_files` lists the files this person handed in, with the day and the number of rows of each, and shows
20 rows of the one file that is named, the first 20 or the page that is asked for. It reads only this person's uploads of these books, and every cell
passes the key check before a row is shown.

`movein_file_header` answers the header row only of a held file, never a
data row: the model names the column map from it. `movein_status` answers
each batch with its old-to-new lines, and the sign-off. Both read only.
"""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core import uploads
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Contract, Input, Result
from erpclaw_core.declarations import ToolPlace

from . import card as card_frame
from . import csv_file
from .batches import signed_off
from .held import _person, held_file

STATUS_LINES = 20
FILE_ROWS = 20


def _tables():
    """The move-in tables module."""
    from . import tables as movein_tables

    return movein_tables


class MoveinFiles(Input):
    file: str | None = Field(
        default=None, min_length=1, max_length=200,
        description="One held file's name, to see its rows, 20 on a page. Left out, the list of the files held.")
    page: int = Field(
        default=1, ge=1, le=100000,
        description="Which 20 rows of the named file to see: 1 is rows 1 to 20, 2 is rows 21 to 40. "
                    "Ignored when no file is named.")


def _day(ctx: Ctx, stamp: datetime) -> str:
    """The day a file was handed in, on the company's clock."""
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(ZoneInfo(ctx.extra.get("time_zone") or "UTC")).date().isoformat()


def _rows_of(ctx: Ctx, row: dict, page: int = 1) -> tuple[int | None, list[str] | None, list[list[str]], str | None]:
    """The rows of one held file: the count, its header, the 20 rows of the page, and why they are not shown. Only
    a CSV file has rows; one that does not parse, or holds a key, shows none and says why."""
    if row["media_type"] != "text/csv":
        return None, None, [], "not a CSV file, so it has no rows"
    try:
        _upload, data = uploads.read(ctx, row["id"])
        parsed = csv_file.parse(data, row["name"])
    except Refusal as refused:
        return None, None, [], refused.message
    return (len(parsed.rows), list(parsed.header),
            [list(entry.cells) for entry in parsed.rows[(page - 1) * FILE_ROWS:page * FILE_ROWS]], None)


def run_movein_files(ctx: Ctx, inp: MoveinFiles) -> Result:
    person = _person(ctx)
    held = uploads.held(ctx, person)
    if inp.file is not None:
        held = [row for row in held if row["name"] == inp.file]
        if not held:
            names = sorted({row["name"] for row in uploads.held(ctx, person)})
            raise Refusal("No held file has that name. Upload the file first; nothing was changed.",
                          "upload_unknown", options=names, field="file",
                          choices=[{"label": name, "ref": name} for name in names])
        held = [max(held, key=lambda row: (row["created_at"], row["id"]))]
    files = []
    for row in held:
        count, header, first, why = _rows_of(ctx, row, inp.page if inp.file is not None else 1)
        entry = {"name": row["name"], "day": _day(ctx, row["created_at"]), "rows": count}
        if why is not None:
            entry["note"] = why
        if inp.file is not None:
            entry.update({"header": header, "first_rows": first})
            if count is not None:
                start = (inp.page - 1) * FILE_ROWS + 1
                entry.update({"page": inp.page, "from_row": start if first else None,
                              "to_row": start + len(first) - 1 if first else None})
        files.append(entry)
    if not files:
        return Result("No files are held for you.", {"files": []})
    if inp.file is None:
        lines = [f"{f['name']}: {f['day']}, " + (f"{f['rows']} rows" if f["rows"] is not None else f["note"])
                 for f in files]
        return Result("\n".join(lines), {"files": files})
    one = files[0]
    if one["rows"] is None:
        return Result(f"{one['name']}: {one['day']}, {one['note'].rstrip('.')}.", {"files": files})
    shown = len(one["first_rows"])
    if inp.page == 1:
        lines = [f"{one['name']}: {one['day']}, {one['rows']} rows. The first {shown}:"]
    elif shown:
        lines = [f"{one['name']}: {one['day']}, {one['rows']} rows. Rows {one['from_row']} to {one['to_row']} "
                 f"of {one['rows']}."]
    else:
        lines = [f"{one['name']}: {one['day']}, {one['rows']} rows. There are no rows on page {inp.page}; "
                 f"the file ends at row {one['rows']}."]
    lines.append(", ".join(one["header"]))
    lines += [", ".join(cells) for cells in one["first_rows"]]
    if inp.page == 1 and one["rows"] > shown:
        lines.append(f"Rows 1 to {shown} of {one['rows']}. Send page 2 for the next {FILE_ROWS}.")
    elif shown and one["to_row"] < one["rows"]:
        lines.append(f"Send page {inp.page + 1} for the next {FILE_ROWS}.")
    return Result("\n".join(lines), {"files": files})


MOVEIN_FILES_CONTRACT = Contract(
    "movein_files", "move_in", "read",
    "List each file held now for this person in these books (kept for 24 hours), a pay file too, with the day and "
    "the number of rows of each. Name one file to see its first 20 rows, and send page 2, 3 and so on to see the "
    "next 20 each: \"Rows 21 to 33 of 33.\" It never shows a file of another person or another company.",
    MoveinFiles, run=run_movein_files)


class MoveinFileHeader(Input):
    file: str = Field(min_length=1, max_length=200, description=card_frame.FILE_DESCRIPTION)


def run_movein_file_header(ctx: Ctx, inp: MoveinFileHeader) -> Result:
    held = held_file(ctx, inp.file)
    header = list(csv_file.header_of(held.data))
    word = "column" if len(header) == 1 else "columns"
    text = f"{held.name} has {len(header)} {word}: {', '.join(header)}. Name the map from these."
    return Result(text, {"file": held.name, "header": header, "columns": len(header)})


MOVEIN_FILE_HEADER_CONTRACT = Contract(
    "movein_file_header", "move_in", "read",
    "Read the header row of a held move-in file: its column names only, never a data row. "
    "Call this before an import, then map each column the import uses to one field of that file kind.",
    MoveinFileHeader, run=run_movein_file_header)


class MoveinStatus(Input):
    batch: int | None = Field(
        default=None, ge=1, description="One batch number. Leave empty for every batch.")


def _account_names(ctx: Ctx, account_ids: set[str]) -> dict[str, str]:
    """Each account as number and name, in one read."""
    if not account_ids:
        return {}
    rows = ctx.conn.execute(select(m.account.c.id, m.account.c.number, m.account.c.name).where(
        m.account.c.company_id == ctx.company_id, m.account.c.id.in_(sorted(account_ids)))).mappings()
    return {row["id"]: f"{row['number']} {row['name']}" for row in rows}


def _batch_lines(ctx: Ctx, tables, batch_id: str, kind: str, limit: int | None) -> tuple[list[dict], int]:
    """A batch's lines oldest first, at most `limit` (nothing: every line),
    and how many more it holds."""
    query = (select(tables.batch_row).where(tables.batch_row.c.batch_id == batch_id)
             .order_by(tables.batch_row.c.row_no))
    entries = list(ctx.conn.execute(query).mappings())
    kept = entries if limit is None else entries[:limit]
    names = _account_names(ctx, {entry["account_id"] for entry in kept
                                 if kind == "balances" and entry["account_id"] is not None})
    lines = []
    for entry in kept:
        if kind == "balances":
            lines.append({"row": entry["row_no"],
                          "account": names.get(entry["account_id"] or "", entry["label"] or ""),
                          "debit": entry["debit"], "credit": entry["credit"], "role": entry["row_role"]})
        else:
            lines.append({"row": entry["row_no"], "old_id": entry["old_ref"], "local": entry["label"]})
    return lines, len(entries) - len(kept)


def _batch_data(ctx: Ctx, tables, batch, limit: int | None) -> dict:
    lines, more = _batch_lines(ctx, tables, batch["id"], batch["kind"], limit)
    data = {"id": batch["number"], "kind": batch["kind"], "file": batch["file_name"],
            "source": batch["source"], "rows": batch["row_count"], "total": batch["total"],
            "date": batch["batch_date"].isoformat(), "state": batch["state"], "lines": lines}
    if more:
        data["more"] = more
    return data


def run_movein_status(ctx: Ctx, inp: MoveinStatus) -> Result:
    tables = _tables()
    query = (select(tables.batch).where(tables.batch.c.company_id == ctx.company_id)
             .order_by(tables.batch.c.number))
    if inp.batch is not None:
        query = query.where(tables.batch.c.number == inp.batch)
    batches = list(ctx.conn.execute(query).mappings())
    if inp.batch is not None and not batches:
        raise Refusal(f"There is no move-in batch {inp.batch}.", "batch_unknown")
    limit = None if inp.batch is not None else STATUS_LINES
    shown = [_batch_data(ctx, tables, batch, limit) for batch in batches]
    signoff = signed_off(ctx)
    data = {"batches": shown, "signoff": None if signoff is None else {
        "date": signoff["signed_on"].isoformat(), "moved": signoff["moved"],
        "number": signoff["journal_number"]}}
    if not shown:
        text = "No move-in batch yet."
    else:
        text = f"{len(shown)} move-in batch{'es' if len(shown) != 1 else ''}."
        if signoff is not None:
            text += f" Signed off on {signoff['signed_on'].isoformat()}."
    return Result(text, data)


MOVEIN_STATUS_CONTRACT = Contract(
    "movein_status", "move_in", "read",
    "Show the move-in batches of these books: each file's kind, rows, totals and old-to-new lines, "
    "and the sign-off. Reads only.",
    MoveinStatus, run=run_movein_status)


CONTRACTS = [MOVEIN_FILES_CONTRACT, MOVEIN_FILE_HEADER_CONTRACT, MOVEIN_STATUS_CONTRACT]

DECLARES = {"tool_areas": {"movein_files": ToolPlace(area="move_in", place=5),
                           "movein_file_header": ToolPlace(area="move_in", place=10),
                           "movein_status": ToolPlace(area="move_in", place=110)}}

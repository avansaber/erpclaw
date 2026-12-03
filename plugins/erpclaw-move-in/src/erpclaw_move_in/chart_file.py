"""A held chart file read into the chart through the chart's checks.

The person drops a CSV file; this tool reads it by name through the shared
move-in frame (the held file, the dedup, the parse, the map and the typed
cells), checks that its header is the export's, and adds its accounts
through the chart's file services. Add mode adds the file's new accounts.
Replace mode takes the file as the whole chart and needs books with no
postings. Nothing posts. Each imported file is one move-in batch, numbered
with the other move-in files.
"""
from __future__ import annotations

import hashlib
from typing import Literal

import pydantic
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.accounts import ROOTS
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.ledger import lock_chain
from erpclaw_core.plugins import call_service

from . import card as card_frame
from .batches import check_new_file, record
from .column_map import Field, TypedRow, check_map, typed_rows
from .csv_file import parse_csv
from .held import held_file

CHART_HEADER = ("number", "name", "root", "role", "group", "parent", "frozen")
HEADER_TEXT = "Row 1 must be the header: " + ",".join(CHART_HEADER) + "."

_FLAGS = ("true", "false")
CHART_VOCABULARY = {
    "number": Field("number", "text", length=20),
    "name": Field("name", "text", length=200),
    "root": Field("root", "word", words=ROOTS),
    "role": Field("role", "text", required=False, length=40),
    "group": Field("group", "word", words=_FLAGS),
    "parent": Field("parent", "text", required=False, length=20),
    "frozen": Field("frozen", "word", words=_FLAGS),
}
COLUMN_MAP = {name: name for name in CHART_HEADER}

KIND = "chart"
SOURCE = "spreadsheet"
_CALLER = "move_in"

_MODE_WORDS = ("add adds the file's new accounts. replace takes the file as the whole chart "
               "and needs books with no postings. Leave empty for add.")


class ImportChart(Input):
    file: str = card_frame.file_field()
    mode: Literal["add", "replace"] | None = pydantic.Field(default=None, description=_MODE_WORDS)

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Adding accounts posts nothing, so it takes no date."""
        return True


def _token(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def _service_row(row: TypedRow) -> dict:
    """One typed row as the chart's file services take it."""
    values = row.values
    return {"row": row.number, "number": values["number"], "name": values["name"], "root": values["root"],
            "role": values["role"], "group": values["group"] == "true", "parent": values["parent"],
            "frozen": values["frozen"] == "true"}


def _plan(ctx: Ctx, inp: ImportChart) -> dict:
    """The held file, the dedup, the parse, the header, the map, the typed
    rows and the chart's preview of them, in that order."""
    held = held_file(ctx, inp.file)
    check_new_file(ctx, held)
    csv_file = parse_csv(held)
    if csv_file.header != CHART_HEADER:
        raise Refusal(HEADER_TEXT, "chart_columns", field="file")
    check_map(CHART_VOCABULARY, csv_file.header, COLUMN_MAP)
    rows = typed_rows(ctx, csv_file, CHART_VOCABULARY, COLUMN_MAP).rows
    mode = inp.mode or "add"
    filed = [_service_row(row) for row in rows]
    out = call_service(ctx, _CALLER, "chart.preview_chart_file", {"mode": mode, "rows": filed})
    return {"held": held, "mode": mode, "rows": rows, "filed": filed, "preview": out}


def _new_rows(ctx: Ctx, plan: dict) -> list[TypedRow]:
    """The file rows the chart adds, in file order: every row in add mode,
    the rows whose number the books do not hold in replace mode."""
    if plan["mode"] == "add":
        return list(plan["rows"])
    held = set(ctx.conn.execute(select(m.account.c.number).where(
        m.account.c.company_id == ctx.company_id)).scalars())
    return [row for row in plan["rows"] if row.values["number"] not in held]


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def preview_import_chart(ctx: Ctx, inp: ImportChart) -> Preview:
    plan = _plan(ctx, inp)
    held, mode, filed, out = plan["held"], plan["mode"], plan["filed"], plan["preview"]
    groups = sum(1 for item in filed if item["group"])
    sh = Shown(ctx.currency)
    sh.line("File", held.name)
    sh.line("Mode", mode)
    if inp.mode is None:
        sh.filled("mode", "add", "standard", "add: you did not send mode, so add is used.")
    sh.line("Rows", f"{_plural(len(filed), 'row', 'rows')}: {_plural(groups, 'group', 'groups')}, "
                    f"{_plural(len(filed) - groups, 'leaf', 'leaves')}")
    sh.line("Roots", f"{len(ROOTS)} roots present")
    new = _new_rows(ctx, plan)
    shown = {row.number: line for row, line in zip(new, out["lines"])}
    card_frame.rows(sh, new, lambda row: shown[row.number])
    if mode == "replace":
        added = _plural(out["added"], "new one", "new ones")
        sh.footer(f"Replace keeps every account of the books; it adds {added}.")
    card_frame.nothing_posted(sh)
    sh.title("Import the chart")
    return Preview(sh.card(), _token(held.sha256, held.name, mode, out["added"], out["groups"],
                                     out["leaves"], out["kept"], *out["lines"]))


def read_set_import_chart(ctx: Ctx, inp: ImportChart) -> list[tuple[str, str]]:
    """The chart preview's read set, as it answers it."""
    return [(table, key) for table, key in _plan(ctx, inp)["preview"]["read_set"]]


def _result(count: int, name: str, number: int, mode: str) -> Result:
    return Result(f"Imported {_plural(count, 'account', 'accounts')} from {name} as batch {number}.",
                  {"batch": number, "mode": mode, "accounts": count})


def commit_import_chart(ctx: Ctx, inp: ImportChart, key: str) -> Result:
    lock_chain(ctx)
    plan = _plan(ctx, inp)
    held, mode, rows = plan["held"], plan["mode"], plan["rows"]
    call_service(ctx, _CALLER, "chart.write_chart_file", {"mode": mode, "rows": plan["filed"]})
    kept = [TypedRow(row.number, {"local_kind": "account",
                                  "label": f"{row.values['number']} {row.values['name']}"})
            for row in rows]
    number = record(ctx, KIND, held, SOURCE, None, kept, mode=mode, operation_key=key)
    return _result(len(rows), held.name, number, mode)


def import_chart_by_key(ctx: Ctx, key: str) -> Result | None:
    from . import tables as movein_tables

    batch = movein_tables.batch
    row = ctx.conn.execute(select(batch).where(
        batch.c.company_id == ctx.company_id, batch.c.kind == KIND,
        batch.c.operation_key == key)).mappings().first()
    if row is None:
        return None
    return _result(row["row_count"], row["file_name"], row["number"], row["mode"])


IMPORT_CHART = WriteContract(
    "import_chart", "move_in", "write",
    "Import a chart of accounts from a held CSV file whose header is number,name,root,role,group,parent,frozen, "
    "as export_chart writes it. Adds accounts; posts nothing.",
    ImportChart, preview=preview_import_chart, commit=commit_import_chart,
    find_by_operation_key=import_chart_by_key, read_set=read_set_import_chart,
    moves_money=False, no_date_reason={"en": "Adding accounts posts nothing."})

CONTRACTS = [IMPORT_CHART]

DECLARES = {"tool_areas": {"import_chart": ToolPlace(area="ledger", place=21)},
            "uses": ["chart.preview_chart_file?", "chart.write_chart_file?"]}

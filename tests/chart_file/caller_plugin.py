"""A planted caller of the chart file services, for the commit-path tests: a card that takes a mode and rows,
previews through preview_chart_file and commits through write_chart_file, plus a card that runs insert_accounts."""
from __future__ import annotations

from typing import Literal

from erpclaw_core.common import Ctx, new_id
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown
from erpclaw_core.manifest import PUBLISHER, Capabilities, Events, Manifest, Source
from erpclaw_core.plugins import Plugin, call_service

NAME = "chartfilecaller"


class FileInput(Input):
    mode: Literal["add", "replace"]
    rows: list[dict]


def _preview_call(ctx: Ctx, inp: FileInput) -> dict:
    return call_service(ctx, NAME, "chart.preview_chart_file", {"mode": inp.mode, "rows": inp.rows})


def preview_file(ctx: Ctx, inp: FileInput) -> Preview:
    out = _preview_call(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Load a chart file")
    shown.line("Rows", f"{out['added']} rows: {out['groups']} groups, {out['leaves']} leaves")
    for pos, line in enumerate(out["lines"]):
        shown.line(f"Line {pos + 1}", line)
    shown.book("Nothing is posted.")
    return Preview(shown.card(), new_id())


def read_set_file(ctx: Ctx, inp: FileInput) -> list[tuple[str, str]]:
    return [("company", ctx.company_id)] + [
        (table, key) for table, key in _preview_call(ctx, inp)["read_set"] if table != "company"]


def commit_file(ctx: Ctx, inp: FileInput, key: str) -> Result:
    out = call_service(ctx, NAME, "chart.write_chart_file", {"mode": inp.mode, "rows": inp.rows})
    return Result(f"Loaded {out['added']} accounts.", dict(out))


def _by_key(ctx: Ctx, key: str) -> Result | None:
    return None


FILE_LOAD = Contract("chart_file_load", NAME, "write", "Load a planted chart file.", FileInput,
                     preview=preview_file, commit=commit_file, find_by_operation_key=_by_key,
                     read_set=read_set_file)


class InsertInput(Input):
    rows: list[dict]


def preview_insert(ctx: Ctx, inp: InsertInput) -> Preview:
    shown = Shown(ctx.currency)
    shown.title("Insert planted accounts")
    shown.line("Rows", str(len(inp.rows)))
    shown.book("Nothing is posted.")
    return Preview(shown.card(), new_id())


def read_set_insert(ctx: Ctx, inp: InsertInput) -> list[tuple[str, str]]:
    from sqlalchemy import select

    from erpclaw_core import models as m

    return [("company", ctx.company_id)] + [("account", aid) for aid in ctx.conn.execute(
        select(m.account.c.id).where(m.account.c.company_id == ctx.company_id)).scalars()]


def commit_insert(ctx: Ctx, inp: InsertInput, key: str) -> Result:
    out = call_service(ctx, NAME, "chart.insert_accounts", {"rows": inp.rows})
    return Result(f"Inserted {out['added']} accounts.", dict(out))


INSERT_RUN = Contract("chart_insert_run", NAME, "write", "Insert planted accounts.", InsertInput,
                      preview=preview_insert, commit=commit_insert, find_by_operation_key=_by_key,
                      read_set=read_set_insert)


def plugin() -> Plugin:
    manifest = Manifest(name=NAME, version="1.0.0", publisher=PUBLISHER, distribution=f"erpclaw-{NAME}",
                        licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
                        engine=">=0.0.1", after_core_revision="0004", depends={}, conflicts=[],
                        owned_tables=[], contracts={c.name: c.effect for c in (FILE_LOAD, INSERT_RUN)},
                        calls=[], events=Events(emits=[], consumes=[]), slots={}, voucher_types=[],
                        capabilities=Capabilities(network=[], files=[]), metrics=[],
                        uses=["chart.preview_chart_file?", "chart.write_chart_file?", "chart.insert_accounts?"])
    return Plugin(manifest=manifest, kind="business-module", contracts=[FILE_LOAD, INSERT_RUN],
                  artifact_digest="0" * 64)

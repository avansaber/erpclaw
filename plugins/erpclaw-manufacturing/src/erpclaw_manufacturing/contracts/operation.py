"""Operations: a named step of making something, with the work center it runs on and its minutes for one unit, which
a bill of materials takes when its own operation line leaves them out; saved and listed by card. Nothing here posts.

The checks a bill of materials' operation line shares are here too: it needs a work center, and its minutes are a
number above zero with at most four places.
"""
from __future__ import annotations

import re

from pydantic import Field
from sqlalchemy import select

from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.textkey import text_key

from erpclaw_manufacturing import tables as t
from erpclaw_manufacturing.contracts.work_center import ExactText, committed, find_center, token

ADD = "add_operation"
LANGUAGE = "en"
TEXT = {"en": {
    "no_work_center": "An operation needs a work center.",
    "bad_minutes": "Minutes must be a number greater than zero.",
    "duplicate": "An operation named {name} already exists.",
    "title": "Add an operation", "operation": "Operation", "work_center": "Work center", "minutes": "Minutes",
    "for_one": "{minutes} for one unit",
    "book": "Saving an operation moves no stock and posts nothing.",
    "added": "Added operation {name}: {minutes} minutes on {center}.",
    "operations": "Operations ({count}).", "no_operations": "There are no operations.",
    "row": "{n}. {name}: {minutes} minutes on {center}",
}}
MINUTES = r"(?:0|[1-9][0-9]{0,13})(?:\.[0-9]{1,4})?"  # a positive number with at most four places


def say(key, **values):
    return TEXT[LANGUAGE][key].format(**values)


def minutes(said: str | None) -> str:
    """Minutes as stored: a number greater than zero with at most four places, as its text."""
    text = (said or "").strip()
    if not re.fullmatch(MINUTES, text) or not any(c in "123456789" for c in text):
        raise Refusal(say("bad_minutes"), "mfg_bad_minutes", field="minutes", value=said)
    return text


def center_of(ctx: Ctx, said: str | None, find=find_center) -> dict:
    """The work center an operation names, found by `find`; none named is refused."""
    if not (said or "").strip():
        raise Refusal(say("no_work_center"), "mfg_no_work_center", field="work_center")
    return find(ctx, said)


def operations(ctx: Ctx) -> list[dict]:
    return [dict(r) for r in ctx.conn.execute(select(t.operation_master).where(
        t.operation_master.c.company_id == ctx.company_id).order_by(t.operation_master.c.name)).mappings()]


def find_operation(ctx: Ctx, said: str) -> dict | None:
    """The saved operation the text names, by its name as stored or compared by its text key; None if none."""
    said = said.strip()
    rows = operations(ctx)
    for row in rows:
        if row["name"] == said:
            return row
    named = [row for row in rows if text_key(row["name"]) == text_key(said)]
    return named[0] if len(named) == 1 else None


# ---------------------------------------------------------------- add_operation

class AddOperation(Input):
    name: str = Field(min_length=1, max_length=100, description="The operation's name, e.g. Cut.")
    work_center: str | None = Field(default=None, max_length=100,
                                    description="The work center it runs on, by its name.")
    minutes: ExactText | None = Field(default=None, max_length=40,
                                      description="Its minutes for one unit, as exact text, e.g. 30 or 7.5.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def _plan(ctx: Ctx, inp: AddOperation) -> tuple[dict, str]:
    taken = find_operation(ctx, inp.name)
    if taken is not None:
        raise Refusal(say("duplicate", name=taken["name"]), "mfg_duplicate_operation", field="name")
    return center_of(ctx, inp.work_center), minutes(inp.minutes)


def preview(ctx: Ctx, inp: AddOperation) -> Preview:
    center, said = _plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title(say("title"))
    sh.line(say("operation"), inp.name)
    sh.line(say("work_center"), center["name"])
    sh.line(say("minutes"), say("for_one", minutes=said))
    sh.book(say("book"))
    return Preview(sh.card(), token(inp.name, center, said))


def read_set(ctx: Ctx, inp: AddOperation) -> list[tuple[str, str]]:
    center, _ = _plan(ctx, inp)
    return [("company", ctx.company_id), ("mfg_work_center", center["id"]),
            *(("mfg_operation", row["id"]) for row in operations(ctx))]


def commit(ctx: Ctx, inp: AddOperation, key: str) -> Result:
    center, said = _plan(ctx, inp)
    ctx.conn.execute(t.operation_master.insert().values(
        id=new_id(), company_id=ctx.company_id, name=inp.name, default_work_center_id=center["id"],
        default_minutes=said, created_at=now()))
    return Result(say("added", name=inp.name, minutes=said, center=center["name"]),
                  {"name": inp.name, "work_center": center["name"], "minutes": said})


# ---------------------------------------------------------------- list_operations

class ListOperations(Input):
    pass


def run_list(ctx: Ctx, inp: ListOperations) -> Result:
    rows = sorted(operations(ctx), key=lambda row: (text_key(row["name"]), row["name"]))
    if not rows:
        return Result(say("no_operations"), {"count": 0, "operations": []})
    names = dict(ctx.conn.execute(select(t.work_center.c.id, t.work_center.c.name).where(
        t.work_center.c.company_id == ctx.company_id)).all())
    listed = [{"name": row["name"], "work_center": names[row["default_work_center_id"]],
               "minutes": row["default_minutes"]} for row in rows]
    text = [say("operations", count=len(rows)),
            *(say("row", n=n, name=x["name"], minutes=x["minutes"], center=x["work_center"])
              for n, x in enumerate(listed, 1))]
    return Result("\n".join(text), {"count": len(rows), "operations": listed})


CONTRACTS = [
    WriteContract(
        ADD, "manufacturing", "write",
        "Add an operation: its name, the work center it runs on and its minutes for one unit, which a bill of "
        "materials takes unless it names its own.", AddOperation,
        preview=preview, commit=commit, find_by_operation_key=lambda ctx, key: committed(ctx, key, ADD),
        read_set=read_set, moves_money=False, no_date_reason={"en": "saving an operation posts nothing."}, policy_class="ask"),
    Contract("list_operations", "manufacturing", "read",
             "List the operations with the work center each runs on and its minutes for one unit.",
             ListOperations, run=run_list),
]

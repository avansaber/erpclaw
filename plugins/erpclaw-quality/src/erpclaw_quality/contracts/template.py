"""Save whole templates for an item and list their checks in order."""
from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.masters import find_item
from erpclaw_core.textkey import text_key

from .. import tables as t
from . import APP, RECORDS_ONLY, committed, token

SAVE = "save_inspection_template"


class Check(Input):
    check: str = Field(max_length=200)
    specification: str = Field(max_length=1000)


class TemplateItem(Input):
    item: str = Field(min_length=1, max_length=200, description="The item's name or ID.")


class SaveTemplate(TemplateItem):
    name: str = Field(min_length=1, max_length=160)
    lines: list[Check] = Field(description="The checks and specifications in the order to show them.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def resolve_item(ctx: Ctx, said: str) -> dict:
    item = models.item
    by_id = ctx.conn.execute(select(item).where(item.c.company_id == ctx.company_id,
                                                item.c.id == said)).mappings().first()
    return dict(by_id) if by_id is not None else find_item(ctx, said)


def check_lines(lines: list[Check]) -> list[dict]:
    if not lines:
        raise Refusal("Add at least one check to the template.", "quality_no_checks")
    if any(not line.check or not line.specification for line in lines):
        raise Refusal("Each check needs a name and what it must show.", "quality_bad_check")
    return [line.model_dump() for line in lines]


def template_rows(ctx: Ctx, item_id: str):
    return select(t.template).where(t.template.c.company_id == ctx.company_id,
                                    t.template.c.item_id == item_id).order_by(
        t.template.c.created_at.desc(), t.template.c.id.desc())


def template_lines(ctx: Ctx, template_id: str) -> list[dict]:
    line = t.template_line
    return [dict(r) for r in ctx.conn.execute(select(line).where(
        line.c.company_id == ctx.company_id, line.c.template_id == template_id).order_by(line.c.line_no)).mappings()]


def newest_template(ctx: Ctx, item: dict, name: str) -> dict:
    row = ctx.conn.execute(template_rows(ctx, item["id"]).where(
        t.template.c.name_key == text_key(name)).limit(1)).mappings().first()
    if row is None:
        raise Refusal(f"There is no inspection template named {name} for {item['name']}.",
                      "quality_unknown_template", field="template")
    return dict(row)


def checks_data(rows: list[dict]) -> list[dict]:
    return [{"check": row["check_text"], "specification": row["specification"]} for row in rows]


def preview_save(ctx: Ctx, inp: SaveTemplate) -> Preview:
    item = resolve_item(ctx, inp.item)
    lines = check_lines(inp.lines)
    shown = Shown(ctx.currency)
    shown.title("Save an inspection template")
    shown.line("Item", item["name"])
    shown.line("Template", inp.name)
    for line in lines:
        shown.line(line["check"], line["specification"])
    shown.book(RECORDS_ONLY)
    return Preview(shown.card(), token(item["id"], item["name"], inp.name, lines))


def read_set_save(ctx: Ctx, inp: SaveTemplate) -> list[tuple[str, str]]:
    return [("item", resolve_item(ctx, inp.item)["id"])]


def commit_save(ctx: Ctx, inp: SaveTemplate, key: str) -> Result:
    item, lines = resolve_item(ctx, inp.item), check_lines(inp.lines)
    template_id = new_id()
    ctx.conn.execute(t.template.insert().values(id=template_id, company_id=ctx.company_id, item_id=item["id"],
                                                name=inp.name, name_key=text_key(inp.name), created_at=now()))
    ctx.conn.execute(t.template_line.insert(), [
        {"id": new_id(), "company_id": ctx.company_id, "template_id": template_id, "line_no": pos,
         "check_text": line["check"], "specification": line["specification"]}
        for pos, line in enumerate(lines, 1)
    ])
    return Result(f"Saved inspection template {inp.name} for {item['name']}.",
                  {"name": inp.name, "item": item["name"], "lines": lines})


def list_templates(ctx: Ctx, inp: TemplateItem) -> Result:
    item = resolve_item(ctx, inp.item)
    rows = ctx.conn.execute(template_rows(ctx, item["id"])).mappings().all()
    data = [{"name": row["name"], "lines": checks_data(template_lines(ctx, row["id"]))} for row in rows]
    text = [f"Inspection templates for {item['name']}."]
    for entry in data:
        text.append(entry["name"])
        text.extend(f"  {line['check']} – {line['specification']}" for line in entry["lines"])
    return Result("\n".join(text), {"item": item["name"], "templates": data})


CONTRACTS = [
    WriteContract(SAVE, APP, "write", "Save a new inspection template for an item with its ordered checks.",
                  SaveTemplate, preview=preview_save, commit=commit_save, read_set=read_set_save,
                  find_by_operation_key=lambda ctx, key: committed(ctx, key, SAVE),
                  moves_money=False, amounts=(), policy_class="ask",
                  no_date_reason={"en": "Saving a template posts nothing to the books."}),
    Contract("list_inspection_templates", APP, "read", "List an item's inspection templates, newest first.",
             TemplateItem, run=list_templates),
]

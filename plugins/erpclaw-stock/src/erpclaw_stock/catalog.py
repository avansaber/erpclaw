"""Item categories and the catalog of what can be sold.

A category is a path such as "Fasteners / Metric": each level hangs under its parent, an item may sit in several
categories, and putting an item in a path makes the levels that do not exist yet. The catalog lists the items that
can be sold, with their code, price and on hand, optionally under one category. Neither tool posts to the books.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal

from pydantic import Field, field_validator
from sqlalchemy import select

from erpclaw_core import dialect, masters, models as m
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import Amount, Contract, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.core_contracts import NOTHING_POSTED, say
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.money import fmt_qty
from erpclaw_core.units import company_units, own_units_words

from . import service as s, tables


MAX_LEVELS = 5
MAX_LEVEL_NAME = 140
PAGE_SIZE = 50
SELLABLE = ("active", "blocked_buy")
ZERO = Decimal(0)


def parse_category_path(value: str) -> list[str]:
    """Levels of a category path: split at /, trimmed, 1 to 5 levels of 1 to 140 characters."""
    if not value.strip():
        raise ValueError("name a category path, e.g. Fasteners / Metric")
    levels = [part.strip() for part in value.split("/")]
    if any(not level for level in levels):
        raise ValueError("each level of a category path names a level, e.g. Fasteners / Metric")
    if len(levels) > MAX_LEVELS:
        raise ValueError(f"a category path holds at most {MAX_LEVELS} levels")
    if any(len(level) > MAX_LEVEL_NAME for level in levels):
        raise ValueError(f"a category level holds at most {MAX_LEVEL_NAME} characters")
    return levels


def _stored_levels(ctx: Ctx) -> list[dict]:
    """Every category level of the company."""
    category = tables.category
    return [dict(r) for r in ctx.conn.execute(select(category).where(
        category.c.company_id == ctx.company_id)).mappings()]


def _resolve(levels: list[str], rows: list[dict]) -> list[dict | None]:
    """Each level's row under its parent, compared without case, or None where the tree has none yet."""
    out: list[dict | None] = []
    parent: str | None = None
    missing = False
    for level in levels:
        folded = level.casefold()
        hit = None if missing else next(
            (r for r in rows if r["parent_id"] == parent and r["name"].casefold() == folded), None)
        out.append(hit)
        if hit is None:
            missing = True
        else:
            parent = hit["id"]
    return out


def _linked(ctx: Ctx, category_id: str, item_id: str) -> bool:
    link = tables.category_item
    return ctx.conn.execute(select(link.c.id).where(
        link.c.company_id == ctx.company_id, link.c.category_id == category_id,
        link.c.item_id == item_id)).first() is not None


# --- put an item in a category ---------------------------------------------------------------------------

class SetItemCategory(Input):
    item: str = Field(min_length=1, max_length=200, description="The name or code of the item.")
    category: str = Field(max_length=1000, description=(
        "The category path, levels split by /, e.g. Fasteners / Metric. Levels that do not exist yet are made."))

    @field_validator("category")
    @classmethod
    def _path(cls, value: str) -> str:
        return " / ".join(parse_category_path(value))

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Putting an item in a category posts nothing, so it takes no date."""
        return True


@dataclass
class CategoryPlan:
    item: dict
    levels: list[str]
    stored: str  # the path as stored: each level's stored name, joined by " / "
    rows: list
    new: list[str]
    read_set: list[tuple[str, str]]


def plan_set_item_category(ctx: Ctx, inp: SetItemCategory) -> CategoryPlan:
    """Resolve the item and the path: which levels exist, which are new, and whether the link already holds."""
    item = masters.find_item(ctx, inp.item)
    levels = parse_category_path(inp.category)
    rows = _resolve(levels, _stored_levels(ctx))
    stored = " / ".join(row["name"] if row is not None else level for row, level in zip(rows, levels))
    if rows[-1] is not None and _linked(ctx, rows[-1]["id"], item["id"]):
        raise Refusal(f"{item['name']} is already in {stored}.", "already_in_category")
    new = [level for level, row in zip(levels, rows) if row is None]
    return CategoryPlan(item, levels, stored, rows, new,
                        [("item", item["id"])] + [("stock_category", row["id"]) for row in rows
                                                 if row is not None])


def preview_set_item_category(ctx: Ctx, inp: SetItemCategory) -> Preview:
    plan = plan_set_item_category(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Put an item in a category")
    sh.line("Item", plan.item["name"])
    sh.line("Category", plan.stored + (f" (new: {', '.join(plan.new)})" if plan.new else ""))
    sh.book(NOTHING_POSTED)
    return Preview(sh.card(), state_token(plan.item["id"], plan.stored, ",".join(plan.new)))


def _level_by_id(ctx: Ctx, level_id: str) -> dict | None:
    category = tables.category
    row = ctx.conn.execute(select(category).where(
        category.c.company_id == ctx.company_id, category.c.id == level_id)).mappings().first()
    return None if row is None else dict(row)


def _level_named(ctx: Ctx, parent_id: str | None, level: str) -> dict | None:
    """The level under its parent, compared without case: a concurrent card may have made it first."""
    category = tables.category
    q = select(category).where(category.c.company_id == ctx.company_id)
    q = q.where(category.c.parent_id.is_(None)) if parent_id is None else q.where(
        category.c.parent_id == parent_id)
    folded = level.casefold()
    hits = sorted((dict(r) for r in ctx.conn.execute(q).mappings() if r["name"].casefold() == folded),
                  key=lambda r: r["name"])
    return hits[0] if hits else None


def commit_set_item_category(ctx: Ctx, inp: SetItemCategory, key: str) -> Result:
    s.authorize(ctx, None, "set_item_category")
    category, link = tables.category, tables.category_item
    plan = plan_set_item_category(ctx, inp)
    parent: str | None = None
    for level, row in zip(plan.levels, plan.rows):
        if row is None:
            level_id = new_id()
            ctx.conn.execute(dialect.insert_on_conflict_do_nothing(ctx, category).values(
                id=level_id, company_id=ctx.company_id, name=level, parent_id=parent,
                created_at=now()))
            row = _level_by_id(ctx, level_id) or _level_named(ctx, parent, level)
        parent = row["id"]
    ctx.conn.execute(dialect.insert_on_conflict_do_nothing(ctx, link).values(
        id=new_id(), company_id=ctx.company_id, category_id=parent,
        item_id=plan.item["id"]))
    return Result(f"{plan.item['name']} is now in {plan.stored}.",
                  {"item": plan.item["name"], "category": plan.stored}, [], [])


def find_set_item_category(ctx: Ctx, key: str) -> Result | None:
    """A committed card by its operation key, from its outcome row (category rows carry no key)."""
    row = ctx.conn.execute(select(m.operation_outcome).where(
        m.operation_outcome.c.key == key, m.operation_outcome.c.company_id == ctx.company_id,
        m.operation_outcome.c.status == "committed")).mappings().first()
    if row is None:
        return None
    result = json.loads(row["result_json"])
    return Result(result.get("text") or "", result.get("data", {}), result.get("figures", []),
                  [Amount(**a) for a in result.get("amounts", [])])


def read_set_set_item_category(ctx: Ctx, inp: SetItemCategory) -> list[tuple[str, str]]:
    return plan_set_item_category(ctx, inp).read_set


SET_ITEM_CATEGORY = WriteContract(
    "set_item_category", "stock", "write",
    "Put an item in a category path such as Fasteners / Metric. Makes levels that do not exist yet. Posts nothing.",
    SetItemCategory, preview=preview_set_item_category, commit=commit_set_item_category,
    find_by_operation_key=find_set_item_category, read_set=read_set_set_item_category,
    moves_money=False, policy_class="routine", no_date_reason={"en": "putting an item in a category posts nothing."})


# --- the catalog -----------------------------------------------------------------------------------------

class ListCatalog(Input):
    category: str | None = Field(default=None, max_length=1000, description=(
        "A category path or one level's name; lists every level under it. "
        "Leave out for every item that can be sold."))
    query: str | None = Field(default=None, min_length=1, max_length=200, description="Code or name to find.")
    page: int = Field(default=1, ge=1, le=1000000,
                      description="Page number, 50 items per page; the first page is 1.")

    @field_validator("category")
    @classmethod
    def _path(cls, value: str | None) -> str | None:
        return None if value is None else " / ".join(parse_category_path(value))


def _full_path(row: dict, by_id: dict) -> str:
    """The level's path as stored, from the roots down."""
    names = [row["name"]]
    parent = row["parent_id"]
    while parent is not None:
        row = by_id[parent]
        names.append(row["name"])
        parent = row["parent_id"]
    return " / ".join(reversed(names))


def _unknown_category(category: str, levels: list[dict], by_id: dict) -> Refusal:
    near = masters.near([{"name": _full_path(row, by_id)} for row in levels], category, plural=True)
    labels = [row["name"] for row in near]
    return Refusal(f"I can't find a category called '{category}'.", "category_unknown",
                   options=labels, field="category", choices=[{"label": n, "ref": n} for n in labels])


def _subtree_ids(levels: list[dict], category: str) -> set[str]:
    """The ids of the named levels and every level under them: a path resolves from the roots, one name anywhere."""
    by_id = {row["id"]: row for row in levels}
    children: dict[str | None, list[str]] = {}
    for row in levels:
        children.setdefault(row["parent_id"], []).append(row["id"])
    names = parse_category_path(category)
    if len(names) > 1:
        rows = _resolve(names, levels)
        if any(row is None for row in rows):
            raise _unknown_category(category, levels, by_id)
        roots = [rows[-1]["id"]]
    else:
        folded = names[0].casefold()
        roots = [row["id"] for row in levels if row["name"].casefold() == folded]
        if not roots:
            raise _unknown_category(category, levels, by_id)
    seen, stack = set(), list(roots)
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        stack.extend(children.get(current, ()))
    return seen


def _sellable_items(ctx: Ctx) -> list[dict]:
    """The items that can be sold: active, or blocked for buying only."""
    rows = [dict(r) for r in ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id)).mappings()]
    return [item for item in rows if (item.get("status") or "active") in SELLABLE]


def _linked_item_ids(ctx: Ctx, wanted: set[str]) -> set[str]:
    link = tables.category_item
    rows = ctx.conn.execute(select(link.c.item_id).where(
        link.c.company_id == ctx.company_id, link.c.category_id.in_(sorted(wanted)))).scalars().all()
    return set(rows)


def _on_hand(ctx: Ctx, item_id: str) -> Decimal:
    """The quantity on hand in all warehouses: the sum of the item's heads."""
    qtys = ctx.conn.execute(select(tables.head.c.qty).where(
        tables.head.c.company_id == ctx.company_id, tables.head.c.item_id == item_id)).scalars().all()
    return sum(qtys, ZERO)


def run_list_catalog(ctx: Ctx, inp: ListCatalog) -> Result:
    sellable = _sellable_items(ctx)
    items = sellable
    if inp.category is not None:
        linked = _linked_item_ids(ctx, _subtree_ids(_stored_levels(ctx), inp.category))
        items = [item for item in items if item["id"] in linked]
    if inp.query is not None:
        items = [item for item in items if masters.filter_matches(
            inp.query, name=item["name"], code=item.get("code"))]
    items.sort(key=lambda item: item["name"])
    total = len(items)
    rows = items[(inp.page - 1) * PAGE_SIZE:inp.page * PAGE_SIZE]
    sh = Shown(ctx.currency)
    lines = []
    all_total = total
    if total == 0 and (inp.category is not None or inp.query is not None):
        all_total = len(sellable)
    if total == 0 and all_total:
        filt = ", ".join(p for p in (inp.category, inp.query) if p is not None)
        lines.append(say("master_no_match", plural="items", name_filter=filt))
        lines.append(say("master_all_one", what="item") if all_total == 1 else
                     say("master_all", count=all_total, plural="items"))
    elif total == 0:
        lines.append(say("no_records", what="item"))
    elif not rows:
        lines.append(say("master_empty_page", plural="items"))
    else:
        lines.append(say("master_page", plural_capitalised="Items", page=inp.page))
    lines.append(say("master_total", plural="items", count=total))
    all_units = company_units(ctx) if rows else []
    for item in rows:
        price = sh.unit_price(item["standard_rate"], "price", item["name"])
        code = item.get("code")
        head = f"{code} {item['name']}" if code else item["name"]
        line = f"{head}: {price} {ctx.currency} per {item['unit']}{own_units_words(ctx, item, all_units)}"
        if item["kind"] == "stock":
            qty = sh.quantity(fmt_qty(_on_hand(ctx, item["id"])), "on_hand", item["name"])
            line += f"; {qty} on hand"
        lines.append(line)
    if not all_total:
        lines.append(say("master_add", article="an", what="item"))
    elif inp.page * PAGE_SIZE < total:
        lines.append(say("master_more", next_page=inp.page + 1, what="item"))
    return Result("\n".join(lines), {"count": total, "page": inp.page}, amounts=sh.amounts)


LIST_CATALOG = Contract(
    "list_catalog", "stock", "read",
    ("Show the items that can be sold, with code, price and on hand, optionally in one category. "
     "Reads only; answers at once."),
    ListCatalog, run=run_list_catalog, amounts=("price", "on_hand"))


CONTRACTS = [SET_ITEM_CATEGORY, LIST_CATALOG]

DECLARES = {"tool_areas": {"set_item_category": ToolPlace(area="stock", place=100),
                           "list_catalog": ToolPlace(area="stock", place=110)}}

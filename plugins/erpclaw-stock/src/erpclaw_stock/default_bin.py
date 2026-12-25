"""The default bin of an item in a warehouse: the record, its card and its read.

A receipt line of the item into the warehouse that names no bin puts its goods away into the default bin, whole;
a bin the line names always wins (`goods_in.apply_default_bin`, the one place both receipt paths call). An item
has at most one default bin in each warehouse: a second set changes it. The default bin is an active bin of that
warehouse when it is set. Nothing posts.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import dialect, masters, models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract
from erpclaw_core.core_contracts import NOTHING_POSTED, say
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.text import same_text

from . import service as s, tables as t
from .bins import find_bin

NAME = "set_default_bin"


def find_default(ctx: Ctx, item_id: str, warehouse_id: str) -> dict | None:
    """The item's default bin row in the warehouse, with its bin's code and active mark, or None."""
    d, b = t.default_bin, t.bin
    row = ctx.conn.execute(select(d.c.id, d.c.bin_id, b.c.code, b.c.active).join(
        b, (b.c.company_id == d.c.company_id) & (b.c.id == d.c.bin_id)).where(
        d.c.company_id == ctx.company_id, d.c.item_id == item_id, d.c.warehouse_id == warehouse_id)).mappings().first()
    return None if row is None else dict(row)


class SetDefaultBin(Input):
    item: str = Field(min_length=1, max_length=200, description="The item name exactly as the owner said it.")
    warehouse: str = Field(min_length=1, max_length=140, description="The warehouse name as the owner said it.")
    bin: str = Field(min_length=1, max_length=40,
                     description="The bin's code as the owner said it: a bin of that warehouse.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Setting a default bin posts nothing, so it takes no date."""
        return True


@dataclass
class DefaultPlan:
    item: dict
    warehouse: dict
    bin: dict
    current: dict | None  # the item's default bin in the warehouse now, if it has one
    read_set: list[tuple[str, str]]


def _elsewhere(ctx: Ctx, warehouse: dict, said: str) -> Refusal | None:
    """The refusal of a code that names no bin of the warehouse but one bin of another warehouse, naming both
    warehouses and this one's codes; None when no other warehouse has such a bin."""
    rows = ctx.conn.execute(select(t.bin.c.code, t.warehouse.c.name).join(
        t.warehouse, (t.warehouse.c.company_id == t.bin.c.company_id) & (t.warehouse.c.id == t.bin.c.warehouse_id)
    ).where(t.bin.c.company_id == ctx.company_id, t.bin.c.warehouse_id != warehouse["id"])).all()
    hits = [r for r in rows if r.code == said] or [r for r in rows if same_text(r.code, said)]
    if len(hits) != 1:
        return None
    codes = sorted(ctx.conn.execute(select(t.bin.c.code).where(
        t.bin.c.company_id == ctx.company_id, t.bin.c.warehouse_id == warehouse["id"])).scalars())
    own = f"{warehouse['name']}'s bins are {', '.join(codes)}." if codes else f"{warehouse['name']} has no bins yet."
    return Refusal(f"{hits[0].code} is a bin of {hits[0].name}, not of {warehouse['name']}. {own}", "bin_unknown",
                   options=codes, bin=said, warehouse=warehouse["name"], field="bin")


def _plan(ctx: Ctx, inp: SetDefaultBin) -> DefaultPlan:
    """Resolve the item, the warehouse and the bin, and check the bin may be the item's default there: a bin of the
    warehouse (a bin of another warehouse is named as such), active, and not already the default."""
    try:
        item = masters.find_item(ctx, inp.item)
    except Refusal as error:
        error.data["field"] = "item"
        raise
    if item["kind"] != "stock":
        raise Refusal(say("service_item_not_stock", name=item["name"]), "item_not_stock", field="item")
    stock = s.stock_item(ctx, item["id"])
    try:
        warehouse = masters.match_noted(ctx, s.warehouses(ctx), inp.warehouse, "warehouse")
    except Refusal as error:
        error.data["field"] = "warehouse"
        raise
    said = inp.bin.strip()
    try:
        found = find_bin(ctx, warehouse["id"], said)
    except Refusal as error:
        elsewhere = _elsewhere(ctx, warehouse, said) if error.code == "bin_unknown" else None
        if elsewhere is not None:
            raise elsewhere from None
        error.data["field"] = "bin"
        raise
    if not found["active"]:
        raise Refusal(f"Bin {found['code']} is not active, so it cannot be a default bin.", "bin_inactive",
                      bin=found["code"], field="bin")
    current = find_default(ctx, item["id"], warehouse["id"])
    if current is not None and current["bin_id"] == found["id"]:
        raise Refusal(f"Bin {found['code']} is already the default bin for {item['name']} in {warehouse['name']}.",
                      "change_missing", bin=found["code"], field="bin")
    rows = [("item", item["id"]), ("stock_item", stock["id"]), ("stock_warehouse", warehouse["id"]),
            ("stock_bin", found["id"])]
    if current is not None:
        rows += [("stock_default_bin", current["id"]), ("stock_bin", current["bin_id"])]
    return DefaultPlan(item, warehouse, found, current, sorted(set(rows)))


def preview_set_default_bin(ctx: Ctx, inp: SetDefaultBin) -> Preview:
    plan = _plan(ctx, inp)
    code = plan.bin["code"]
    sh = Shown(ctx.currency)
    sh.title("Set a default bin")
    sh.line("Item", plan.item["name"])
    sh.line("Warehouse", plan.warehouse["name"])
    sh.line("Default bin", code if plan.current is None else f"{plan.current['code']} → {code}")
    sh.line("Receipts", f"A receipt line of {plan.item['name']} into {plan.warehouse['name']} that names no bin is "
                        f"put away into {code}.")
    sh.book(NOTHING_POSTED)
    card = sh.card()
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": plan.read_set}, sort_keys=True).encode())
    return Preview(card, token.hexdigest())


def read_set_set_default_bin(ctx: Ctx, inp: SetDefaultBin) -> list[tuple[str, str]]:
    return _plan(ctx, inp).read_set


def commit_set_default_bin(ctx: Ctx, inp: SetDefaultBin, key: str) -> Result:
    s.authorize(ctx, None, NAME)
    plan = _plan(ctx, inp)
    d = t.default_bin
    if plan.current is None:
        row_id = ctx.conn.execute(dialect.insert_on_conflict_do_nothing(ctx, d).values(
            id=new_id(), company_id=ctx.company_id, item_id=plan.item["id"], warehouse_id=plan.warehouse["id"],
            bin_id=plan.bin["id"], created_at=now()).returning(d.c.id)).scalar_one_or_none()
        if row_id is None:  # another card set a default for the pair since this card's checks
            raise Refusal("The default bin changed since this card was shown, so nothing was saved; ask again for a "
                          "fresh card.", "stale", table="stock_default_bin")
    else:
        row_id = plan.current["id"]
        ctx.conn.execute(d.update().where(d.c.company_id == ctx.company_id, d.c.id == row_id).values(
            bin_id=plan.bin["id"]))
    data = {"item": plan.item["name"], "warehouse": plan.warehouse["name"], "bin": plan.bin["code"]}
    detail = {**data, "was": plan.current["code"]} if plan.current is not None else data
    audit(ctx, NAME, "stock_default_bin", row_id, detail=detail)
    return Result(f"Bin {plan.bin['code']} is now the default bin for {plan.item['name']} in "
                  f"{plan.warehouse['name']}.", data, [], [])


def find_set_default_bin(ctx: Ctx, key: str) -> Result | None:
    """A committed card by its operation key, from its outcome row (the default bin row carries no key)."""
    raw = ctx.conn.execute(select(m.operation_outcome.c.result_json).join(
        m.approval, m.approval.c.id == m.operation_outcome.c.approval_id).where(
        m.operation_outcome.c.company_id == ctx.company_id, m.operation_outcome.c.key == key,
        m.operation_outcome.c.status == "committed", m.approval.c.contract == NAME)).scalar_one_or_none()
    if raw is None:
        return None
    saved = json.loads(raw)
    return Result(saved.get("text") or "", saved.get("data") or {}, saved.get("figures", []), [])


SET_DEFAULT_BIN = WriteContract(
    NAME, "stock", "write",
    "Set the bin of a warehouse that an item's goods go into when a receipt line names no bin. A second set "
    "changes it; a bin named on a receipt line always wins. Posts nothing.",
    SetDefaultBin, preview=preview_set_default_bin, commit=commit_set_default_bin,
    find_by_operation_key=find_set_default_bin, read_set=read_set_set_default_bin,
    moves_money=False, no_date_reason={"en": "setting a default bin posts nothing."}, amounts=(),
    policy_class="routine")

CONTRACTS = [SET_DEFAULT_BIN]
SERVICES: list = []

DECLARES = {"tool_areas": {NAME: ToolPlace(area="stock", place=140)}}

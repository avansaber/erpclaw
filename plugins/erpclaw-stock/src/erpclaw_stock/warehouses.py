"""Warehouses by chat: adding, changing and listing them.

Adding follows the setup rules the stock service owns (one name, one
inventory account, one default); changing renames and moves the default
flag, never the account; listing shows each warehouse with its account
and the value its heads hold. Nothing here posts.
"""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.core_contracts import NOTHING_POSTED, say
from erpclaw_core.declarations import AreaDecl, ToolPlace
from erpclaw_core.masters import _match, normalise_name
from erpclaw_core.money import quantize

from . import service as s
from . import tables as t
from .setup_names import warehouse_name

ZERO = Decimal(0)

#: Where the three tools sit for the loader that groups tools by area: the
#: set-up area, which this module opens for the tools that join it later.
DECLARES = {
    "areas": [AreaDecl(key="stock_setup", words="warehouses, barcodes, item categories and the catalog; "
                                                "stock by item, warehouse, lot and serial", place=74)],
    "tool_areas": {"add_warehouse": ToolPlace(area="stock_setup", place=10),
                   "change_warehouse": ToolPlace(area="stock_setup", place=20),
                   "list_warehouses": ToolPlace(area="stock_setup", place=30)},
}


def _token(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def _committed(ctx: Ctx, key: str) -> Result | None:
    out = ctx.conn.execute(select(m.operation_outcome).where(
        m.operation_outcome.c.key == key,
        m.operation_outcome.c.company_id == ctx.company_id,
        m.operation_outcome.c.status == "committed")).mappings().first()
    if out is None:
        return None
    saved = json.loads(out["result_json"])
    return Result(saved.get("text") or "", saved.get("data") or {})


def _stock_accounts(ctx: Ctx) -> list[dict]:
    return [dict(r) for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id,
        m.account.c.account_type == "stock").order_by(m.account.c.number)).mappings()]


def _resolve_account(ctx: Ctx, said: str | None) -> dict | None:
    """The named inventory account, by number or name; None when none named."""
    if said is None:
        return None
    text = said.strip()
    rows = [dict(r) for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id)).mappings()]
    for row in rows:
        if row["number"] == text:
            return row
    return _match(_stock_accounts(ctx), text, "account")


# --- add_warehouse -----------------------------------------------------


class AddWarehouse(Input):
    name: str = Field(min_length=1, max_length=140,
                      description="The warehouse name as the owner said it.")
    account: str | None = Field(default=None, min_length=1, max_length=200,
                                description="Its inventory account number or name, if the owner named one.")
    default: bool = Field(default=False,
                          description="True to make it the company's default warehouse.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def _add_plan(ctx: Ctx, inp: AddWarehouse) -> tuple[str, dict, bool, str | None]:
    """The cleaned name, the resolved account row, the default flag and the
    filled account number (set when none was named)."""
    wanted = _resolve_account(ctx, inp.account)
    try:
        preview = s.preview_create_warehouse(
            ctx, inp.name, wanted["id"] if wanted else None, default=inp.default)
    except Refusal as exc:
        if exc.code != "default_warehouse_exists":
            raise
        prev = next(w for w in s.warehouses(ctx) if w["is_default"])
        raise Refusal(f"{ctx.company_name}'s default warehouse is already {prev['name']}. "
                      f"Add {warehouse_name(inp.name)} without the default, then use "
                      f"change_warehouse to move the default.", exc.code,
                      **exc.data) from None
    account = {"id": preview["account"]["account"], "number": preview["account"]["number"],
               "name": preview["account"]["name"]}
    filled = preview["account"]["number"] if inp.account is None else None
    return preview["name"], account, preview["company_default"], filled


def preview_add_warehouse(ctx: Ctx, inp: AddWarehouse) -> Preview:
    name, account, default, filled = _add_plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.line("Warehouse", name)
    sh.line("Inventory account", f"{account['number']} {account['name']}")
    sh.line("Default", "yes" if default else "no")
    sh.book(NOTHING_POSTED)
    if filled is not None:
        sh.filled("account", filled, "only_one",
                  f"{filled}: you did not name an account, and it is the only inventory account.")
    sh.title("Add a warehouse")
    return Preview(sh.card(), _token(name, account["id"], account["number"], default, filled))


def read_set_add_warehouse(ctx: Ctx, inp: AddWarehouse) -> list[tuple[str, str]]:
    _add_plan(ctx, inp)
    rows = [("company", ctx.company_id)]
    rows += [("stock_warehouse", w["id"]) for w in s.warehouses(ctx)]
    rows += [("account", aid) for aid in ctx.conn.execute(select(m.account.c.id).where(
        m.account.c.company_id == ctx.company_id)).scalars()]
    return rows


def commit_add_warehouse(ctx: Ctx, inp: AddWarehouse, key: str) -> Result:
    name, account, default, _ = _add_plan(ctx, inp)
    s.authorize(ctx, None, "add_warehouse")
    wid = s.create_warehouse(ctx, name, account["id"], default=default)
    audit(ctx, "add_warehouse", "stock_warehouse", wid,
          detail={"name": name, "account": account["number"], "default": default})
    return Result(f"Added the warehouse {name}.", {"name": name})


# --- change_warehouse --------------------------------------------------


class ChangeWarehouse(Input):
    warehouse: str = Field(min_length=1, max_length=140,
                           description="The warehouse name as the owner said it.")
    name: str | None = Field(default=None, min_length=1, max_length=140,
                             description="The new name, if changed.")
    default: bool | None = Field(default=None,
                                 description="True to make it the company's default warehouse.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def _change_plan(ctx: Ctx, inp: ChangeWarehouse) -> tuple[dict, str | None, bool, dict | None]:
    """The warehouse row, the new name (None when unchanged), whether the
    default moves to it, and the old default (None when none or unchanged)."""
    row = _match(s.warehouses(ctx), inp.warehouse, "warehouse")
    new_name = None
    if inp.name is not None:
        cleaned = warehouse_name(inp.name)
        if cleaned != row["name"]:
            for other in s.warehouses(ctx):
                if other["id"] != row["id"] and normalise_name(other["name"]) == normalise_name(cleaned):
                    raise Refusal(f"{ctx.company_name} already has a warehouse called {other['name']}.",
                                  "warehouse_exists", warehouse=other["id"], name=other["name"])
            new_name = cleaned
    move_default = False
    old_default = None
    if inp.default is True and not row["is_default"]:
        move_default = True
        old_default = next((w for w in s.warehouses(ctx) if w["is_default"]), None)
    if inp.default is False and row["is_default"]:
        raise Refusal(f"{row['name']} is the default warehouse; make another warehouse the default instead.",
                      "warehouse_default_required", warehouse=row["id"])
    if new_name is None and not move_default:
        raise Refusal(say("change_missing"), "change_missing")
    return row, new_name, move_default, old_default


def preview_change_warehouse(ctx: Ctx, inp: ChangeWarehouse) -> Preview:
    row, new_name, move_default, old_default = _change_plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.line("Warehouse", row["name"])
    if new_name is not None:
        sh.line("Name", f"{row['name']} → {new_name}")
    if move_default:
        if old_default is not None:
            sh.line("Default", f"no → yes ({old_default['name']} stops being the default)")
        else:
            sh.line("Default", "no → yes")
    sh.book(NOTHING_POSTED)
    sh.title("Change a warehouse")
    return Preview(sh.card(), _token(row["id"], row["name"], new_name, move_default,
                                     old_default["id"] if old_default else None))


def read_set_change_warehouse(ctx: Ctx, inp: ChangeWarehouse) -> list[tuple[str, str]]:
    row, _, _, old_default = _change_plan(ctx, inp)
    rows = [("stock_warehouse", row["id"])]
    if old_default is not None:
        rows.append(("stock_warehouse", old_default["id"]))
    return rows


def commit_change_warehouse(ctx: Ctx, inp: ChangeWarehouse, key: str) -> Result:
    row, new_name, move_default, old_default = _change_plan(ctx, inp)
    s.authorize(ctx, None, "change_warehouse")
    if old_default is not None:
        ctx.conn.execute(t.warehouse.update().where(
            t.warehouse.c.company_id == ctx.company_id,
            t.warehouse.c.id == old_default["id"]).values(is_default=False))
    target = t.warehouse.update().where(
        t.warehouse.c.company_id == ctx.company_id, t.warehouse.c.id == row["id"])
    if new_name is not None and move_default:
        ctx.conn.execute(target.values(name=new_name, is_default=True))
    elif new_name is not None:
        ctx.conn.execute(target.values(name=new_name))
    else:
        ctx.conn.execute(target.values(is_default=True))
    done = new_name if new_name is not None else row["name"]
    audit(ctx, "change_warehouse", "stock_warehouse", row["id"],
          detail={"name": done, "default": row["is_default"] or move_default})
    return Result(f"Changed the warehouse {done}.", {"name": done})


# --- list_warehouses ---------------------------------------------------


class ListWarehouses(Input):
    pass


def run_list_warehouses(ctx: Ctx, inp: ListWarehouses) -> Result:
    rows = s.warehouses(ctx)
    accounts = {r["id"]: r for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id)).mappings()}
    sh = Shown(ctx.currency)
    lines = []
    data_accounts = {}
    for wh in rows:
        acc = accounts[wh["account_id"]]
        data_accounts[wh["name"]] = acc["number"]
        total = ctx.conn.execute(select(t.head.c.value).where(
            t.head.c.company_id == ctx.company_id,
            t.head.c.warehouse_id == wh["id"])).scalars().all()
        value = quantize(sum(total, ZERO), ctx.currency)
        shown = sh.amount(value, "value", wh["name"])
        bit = f"{wh['name']}: {acc['number']} {acc['name']}, value {shown} {ctx.currency}"
        if wh["is_default"]:
            bit += " (default)"
        lines.append(bit)
    if not rows:
        return Result("There are no warehouses.", {"count": 0, "default": None, "accounts": {}})
    default = next((w["name"] for w in rows if w["is_default"]), None)
    text = f"Warehouses ({len(rows)}).\n" + "\n".join(lines)
    return Result(text, {"count": len(rows), "default": default, "accounts": data_accounts},
                  amounts=sh.amounts)


ADD_WAREHOUSE = WriteContract(
    "add_warehouse", "stock", "write",
    "Add a warehouse with its inventory account.",
    AddWarehouse, preview=preview_add_warehouse, commit=commit_add_warehouse,
    find_by_operation_key=_committed, read_set=read_set_add_warehouse,
    moves_money=False, no_date_reason={"en": "adding a warehouse posts nothing."},
    amounts=())

CHANGE_WAREHOUSE = WriteContract(
    "change_warehouse", "stock", "write",
    "Rename a warehouse or move the company's default to it.",
    ChangeWarehouse, preview=preview_change_warehouse, commit=commit_change_warehouse,
    find_by_operation_key=_committed, read_set=read_set_change_warehouse,
    moves_money=False, no_date_reason={"en": "changing a warehouse posts nothing."},
    amounts=())

LIST_WAREHOUSES = Contract(
    "list_warehouses", "stock", "read",
    "List the warehouses with their inventory account and the value on hand.",
    ListWarehouses, run=run_list_warehouses, amounts=("value",))

CONTRACTS = [ADD_WAREHOUSE, CHANGE_WAREHOUSE, LIST_WAREHOUSES]

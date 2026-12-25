"""Bins by chat: adding a bin to a warehouse, renaming it, moving goods between bins, and reading bin stock.

Every bin and every quantity lives in the stock plugin; these tools reach it through stock's declared services
only, and code there makes every check and every figure. A bin holds a quantity and no value, so nothing here
posts: a move between places of one warehouse changes neither the head nor the warehouse total.
"""
from __future__ import annotations

import json
from decimal import Decimal
from typing import Annotated

from pydantic import Field, WithJsonSchema

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.masters import find_item, match_noted
from erpclaw_core.money import to_decimal
from erpclaw_core.outcomes import committed_result
from erpclaw_core.plugins import call_service

CALLER = "warehouse"
NOTHING_POSTS = "Nothing posts to the books."
NOTHING_MOVES = "Nothing posts to the books: the warehouse total is unchanged."
UNASSIGNED = "unassigned"

Quantity = Annotated[Decimal, Field(gt=0, max_digits=18, decimal_places=4),
                     WithJsonSchema({"type": "number", "exclusiveMinimum": 0})]


def _stock(ctx: Ctx, service: str, **inp) -> dict:
    return call_service(ctx, CALLER, f"stock.{service}", inp)


def _warehouse(ctx: Ctx, said: str) -> dict:
    """The warehouse the owner named, from stock's list, by the core's name rules."""
    rows = [{"id": w["warehouse"], "name": w["name"]} for w in _stock(ctx, "list_warehouses")["warehouses"]]
    return match_noted(ctx, rows, said, "warehouse")


def _bin(ctx: Ctx, warehouse: dict, said: str | None) -> dict | None:
    """The bin the owner named in the warehouse, or None for the unassigned stock when none was named."""
    if not said:
        return None
    return _stock(ctx, "find_bin", warehouse=warehouse["id"], code=said)


def _read_set(ctx: Ctx, out: dict) -> list[tuple[str, str]]:
    return sorted({("company", ctx.company_id), *(tuple(r) for r in out["read_set"])})


class AddBin(Input):
    warehouse: str = Field(min_length=1, max_length=140, description="The warehouse name as the owner said it.")
    code: str = Field(min_length=1, max_length=40, description="The new bin's code exactly as the owner said it.")
    kind: str | None = Field(default=None, max_length=20,
                             description="What the place is, only if the owner said: bin, shelf, rack, cold_room, "
                                         "stage or quarantine; otherwise a plain bin.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def _add_plan(ctx: Ctx, inp: AddBin) -> dict:
    wh = _warehouse(ctx, inp.warehouse)
    return {"warehouse": wh, "kind": inp.kind or "bin",
            "out": _stock(ctx, "preview_make_bin", warehouse=wh["id"], code=inp.code, kind=inp.kind or "bin")}


def preview_add_bin(ctx: Ctx, inp: AddBin) -> Preview:
    out = _add_plan(ctx, inp)["out"]
    sh = Shown(ctx.currency)
    sh.title("Add a bin")
    sh.line("Warehouse", out["warehouse_name"])
    sh.line("Bin", out["code"])
    sh.line("Kind", out["kind"])
    sh.book(NOTHING_POSTS)
    if inp.kind is None:
        sh.filled("kind", "bin", "default", "bin: you did not name a kind, so the place is a plain bin.")
    card = sh.card()
    return Preview(card, state_token(json.dumps({"card": card.as_dict(), "rows": out["read_set"]}, sort_keys=True, default=str)))


def read_set_add_bin(ctx: Ctx, inp: AddBin) -> list[tuple[str, str]]:
    return _read_set(ctx, _add_plan(ctx, inp)["out"])


def commit_add_bin(ctx: Ctx, inp: AddBin, key: str) -> Result:
    plan = _add_plan(ctx, inp)
    made = _stock(ctx, "make_bin", warehouse=plan["warehouse"]["id"], code=inp.code, kind=plan["kind"])
    return Result(f"Added bin {made['code']} to {made['warehouse_name']}.",
                  {"code": made["code"], "warehouse": made["warehouse_name"]}, [], [])


class RenameBin(Input):
    warehouse: str = Field(min_length=1, max_length=140, description="The warehouse name as the owner said it.")
    bin: str = Field(min_length=1, max_length=40, description="The bin's code now, as the owner said it.")
    code: str | None = Field(default=None, min_length=1, max_length=40,
                             description="The bin's new code exactly as the owner said it.")
    active: bool | None = Field(default=None,
                                description="Only if the owner said: false to make the bin inactive (it must be "
                                            "empty), true to make it active again.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def _rename_plan(ctx: Ctx, inp: RenameBin) -> dict:
    wh = _warehouse(ctx, inp.warehouse)
    found = _bin(ctx, wh, inp.bin)
    return {"warehouse": wh, "bin": found,
            "out": _stock(ctx, "preview_change_bin", warehouse=wh["id"], bin=found["bin"], code=inp.code,
                          active=inp.active)}


def preview_rename_bin(ctx: Ctx, inp: RenameBin) -> Preview:
    out = _rename_plan(ctx, inp)["out"]
    sh = Shown(ctx.currency)
    sh.title("Rename a bin" if out["new_code"] is not None else "Change a bin")
    sh.line("Warehouse", out["warehouse_name"])
    if out["new_code"] is not None:
        sh.line("Bin", f"{out['code']} → {out['new_code']}")
    else:
        sh.line("Bin", out["code"])
    if out["new_active"] is not None:
        sh.line("Active", "no → yes" if out["new_active"] else "yes → no")
    sh.book(NOTHING_POSTS)
    card = sh.card()
    return Preview(card, state_token(json.dumps({"card": card.as_dict(), "rows": out["read_set"]}, sort_keys=True, default=str)))


def read_set_rename_bin(ctx: Ctx, inp: RenameBin) -> list[tuple[str, str]]:
    return _read_set(ctx, _rename_plan(ctx, inp)["out"])


def commit_rename_bin(ctx: Ctx, inp: RenameBin, key: str) -> Result:
    plan = _rename_plan(ctx, inp)
    done = _stock(ctx, "change_bin", warehouse=plan["warehouse"]["id"], bin=plan["bin"]["bin"], code=inp.code,
                  active=inp.active)
    code = done["new_code"] or done["code"]
    active = done["active"] if done["new_active"] is None else done["new_active"]
    said = [f"renamed bin {done['code']} to {done['new_code']}"] if done["new_code"] is not None else []
    if done["new_active"] is not None:
        said.append(f"made bin {code} {'active' if done['new_active'] else 'inactive'}")
    return Result(f"In {done['warehouse_name']}, {' and '.join(said)}.",
                  {"code": code, "warehouse": done["warehouse_name"], "active": active}, [], [])


class MoveBetweenBins(Input):
    warehouse: str = Field(min_length=1, max_length=140, description="The warehouse name as the owner said it.")
    item: str = Field(min_length=1, max_length=200, description="The item name exactly as said.")
    from_bin: str | None = Field(default=None, max_length=40,
                                 description="The bin the goods leave, as the owner said it; leave it out for "
                                             "stock that sits in no bin yet.")
    to_bin: str | None = Field(default=None, max_length=40,
                               description="The bin the goods go into, as the owner said it; leave it out to "
                                           "take them back out of every bin.")
    quantity: Quantity = Field(description="How many to move, in the item's stock unit.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def _move_input(ctx: Ctx, inp: MoveBetweenBins) -> dict:
    wh = _warehouse(ctx, inp.warehouse)
    source, target = _bin(ctx, wh, inp.from_bin), _bin(ctx, wh, inp.to_bin)
    return {"item": find_item(ctx, inp.item)["id"], "warehouse": wh["id"],
            "from_bin": source["bin"] if source else None, "to_bin": target["bin"] if target else None,
            "quantity": format(inp.quantity, "f")}


def preview_move_between_bins(ctx: Ctx, inp: MoveBetweenBins) -> Preview:
    out = _stock(ctx, "preview_bin_move", **_move_input(ctx, inp))
    unit = out["unit"]
    sh = Shown(ctx.currency)
    sh.title("Move goods between bins")
    sh.line("Item", f"{sh.quantity(to_decimal(out['quantity']))} {unit} of {out['item_name']} in "
                    f"{out['warehouse_name']}")
    sh.line(f"From {out['from_place']['code']}", f"{sh.quantity(to_decimal(out['from_place']['after']))} {unit} left")
    sh.line(f"To {out['to_place']['code']}",
            f"{sh.quantity(to_decimal(out['to_place']['after']))} {unit} after the move")
    sh.line("Warehouse total", f"{sh.quantity(to_decimal(out['on_hand']))} {unit}, value "
                               f"{sh.amount(to_decimal(out['value']))} {out['currency']}, unchanged")
    sh.book(NOTHING_MOVES)
    card = sh.card()
    return Preview(card, state_token(json.dumps({"card": card.as_dict(), "rows": out["read_set"]}, sort_keys=True, default=str)))


def read_set_move_between_bins(ctx: Ctx, inp: MoveBetweenBins) -> list[tuple[str, str]]:
    return _read_set(ctx, _stock(ctx, "preview_bin_move", **_move_input(ctx, inp)))


def commit_move_between_bins(ctx: Ctx, inp: MoveBetweenBins, key: str) -> Result:
    done = _stock(ctx, "move_bin_stock", **_move_input(ctx, inp))
    source, target = done["from_place"]["code"], done["to_place"]["code"]
    return Result(f"Moved {done['quantity']} {done['unit']} of {done['item_name']} from {source} to {target} in "
                  f"{done['warehouse_name']}. Nothing posted.",
                  {"from_bin": source, "to_bin": target, "quantity": done["quantity"]}, [], [])


class GetBinStock(Input):
    item: str = Field(min_length=1, max_length=200, description="The item name exactly as said.")
    warehouse: str | None = Field(default=None, min_length=1, max_length=140,
                                  description="The warehouse only if named; otherwise every warehouse.")


def run_get_bin_stock(ctx: Ctx, inp: GetBinStock) -> Result:
    """Each bin that holds the item, then the unassigned rest on its own line, warehouse by warehouse: the
    quantity, and the value read pro rata from the warehouse's stock value."""
    item = find_item(ctx, inp.item)
    if inp.warehouse is not None:
        warehouses = [_warehouse(ctx, inp.warehouse)]
    else:
        warehouses = [{"id": w["warehouse"], "name": w["name"]}
                      for w in _stock(ctx, "list_warehouses")["warehouses"]]
    sh = Shown(ctx.currency)
    lines = []
    for wh in warehouses:
        found = _stock(ctx, "bin_quantities", item=item["id"], warehouse=wh["id"])
        places = [(p["code"], p["qty"], p["value"]) for p in found["bins"]]
        places.append((UNASSIGNED, found["unassigned_qty"], found["unassigned_value"]))
        for code, qty, value in places:
            if to_decimal(qty) == 0:
                continue
            of = f"{wh['name']} | {code} | {item['name']}"
            lines.append(f"{wh['name']}, {code}: {sh.quantity(to_decimal(qty), 'bin_qty', of)} {item['unit']}, "
                         f"value {sh.amount(to_decimal(value), 'bin_value', of)} {ctx.currency}")
    if not lines:
        return Result(f"No stock of {item['name']} sits in a warehouse.", {"count": 0})
    return Result(f"Bin stock of {item['name']} ({len(lines)}).\n" + "\n".join(lines), {"count": len(lines)},
                  amounts=sh.amounts)


ADD_BIN = WriteContract(
    "add_bin", CALLER, "write", "Add a bin, shelf or other named place to a warehouse; it posts nothing.",
    AddBin, preview=preview_add_bin, commit=commit_add_bin,
    find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract="add_bin"),
    read_set=read_set_add_bin, moves_money=False, policy_class="routine",
    no_date_reason={"en": "adding a bin posts nothing."},
    amounts=())

RENAME_BIN = WriteContract(
    "rename_bin", CALLER, "write",
    "Give a bin a new code, or make an empty bin inactive or active again; it posts nothing.",
    RenameBin, preview=preview_rename_bin, commit=commit_rename_bin,
    find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract="rename_bin"),
    read_set=read_set_rename_bin, moves_money=False, policy_class="routine",
    no_date_reason={"en": "changing a bin posts nothing."},
    amounts=())

MOVE_BETWEEN_BINS = WriteContract(
    "move_between_bins", CALLER, "write",
    "Move goods between bins of one warehouse, or between a bin and the stock in no bin; it posts nothing and "
    "the warehouse total stays the same.",
    MoveBetweenBins, preview=preview_move_between_bins, commit=commit_move_between_bins,
    find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract="move_between_bins"),
    read_set=read_set_move_between_bins, moves_money=False, policy_class="routine",
    no_date_reason={"en": "moving goods between bins posts nothing."}, amounts=())

GET_BIN_STOCK = Contract(
    "get_bin_stock", CALLER, "read",
    "Show how much of an item each bin holds, and the stock in no bin, with the value of each.",
    GetBinStock, run=run_get_bin_stock, amounts=("bin_qty", "bin_value"))

CONTRACTS = [ADD_BIN, RENAME_BIN, MOVE_BETWEEN_BINS, GET_BIN_STOCK]

DECLARES = {
    "tool_areas": {"add_bin": ToolPlace(area="warehouse", place=10),
                   "rename_bin": ToolPlace(area="warehouse", place=20),
                   "move_between_bins": ToolPlace(area="warehouse", place=30),
                   "get_bin_stock": ToolPlace(area="warehouse", place=40)},
    "uses": ["stock.list_warehouses", "stock.find_bin", "stock.bin_quantities", "stock.preview_bin_move",
             "stock.move_bin_stock", "stock.preview_make_bin", "stock.make_bin", "stock.preview_change_bin",
             "stock.change_bin"],
}

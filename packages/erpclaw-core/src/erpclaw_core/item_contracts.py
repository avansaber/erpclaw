"""Item records by chat: adding, changing and listing items.

Split out of `core_contracts.py`: the item actions live here, following the
`dimension_contracts.py` pattern. `core_contracts.py` re-exports every moved name, so no import
elsewhere changes. This module imports nothing from `core_contracts` at load: the owner wording
(`say`), the posted-nothing line and the name shape are read lazily inside functions, and the
`_committed`, `resolution_field` and `Price` copies below are identical to core's.
The list input extends the shared one of `party_contracts`; the change path lives here.
"""
from __future__ import annotations

import json
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, ValidationInfo, WithJsonSchema, field_validator
from sqlalchemy import select

from . import models as m
from .codes import ensure_unique_code, next_code, peek_code
from .common import Ctx, Refusal, audit
from .contracts import Contract, Input, Preview, Result, Shown, WriteContract, state_token
from .masters import _near, _norm, _same_name, create_item, find_item
from .money import fmt_qty
from .party_contracts import ListMasters
from .plugins import call_service


def resolution_field(kind: str, **how) -> dict:
    """How the assistant resolves a field from the owner's words (kept out of the tool schema)."""
    return {"erpclaw": {"kind": kind, **how}}


# Keep existing core declarations compatible; plugins use the public name.
_mark = resolution_field


def _no_float(v):
    if isinstance(v, (float, bool)):
        raise ValueError("a price must be exact (text or integer), never floating point")
    return v


Price = Annotated[Decimal, BeforeValidator(_no_float), Field(gt=0, max_digits=18, decimal_places=4),
                  WithJsonSchema({"type": "string"})]



def _committed(ctx: Ctx, key: str) -> Result | None:
    """A committed setup or master by its operation key, from its outcome row (its rows carry no key)."""
    o = ctx.conn.execute(select(m.operation_outcome).where(m.operation_outcome.c.key == key,
                                                           m.operation_outcome.c.company_id == ctx.company_id,
                                                           m.operation_outcome.c.status == "committed")).mappings().first()
    if o is None:
        return None
    r = json.loads(o["result_json"])
    return Result(r.get("text") or "", r.get("data") or {})


# --- add_item ----------------------------------------------------------------------------------------

def _price_question(ctx: Ctx, args: dict) -> tuple[str, list[str]]:
    from .core_contracts import say

    return say("item_price_missing", name=args.get("name") or "it"), []


class AddItem(Input):
    name: Annotated[str, _mark("text")] = Field(
        min_length=1, max_length=200, description="The item's name exactly as the owner said it.")
    unit: Annotated[str | None, _mark("text")] = Field(
        default=None, min_length=1, max_length=20,
        description=("Leave this out when the owner did not say a unit. "
                     "Else the unit it is sold in, e.g. each, hour, meter."))
    price: Annotated[Price | None, _mark("figure", ask=_price_question)] = Field(
        default=None, description="The selling price as exact decimal text, e.g. 25.00.")
    kind: Literal["service", "stock"] | None = Field(
        default=None, description="Leave this out when the owner did not say. Else service or stock.")
    valuation_method: Literal["fifo", "moving_average"] | None = Field(
        default=None, description="fifo or moving_average, for goods kept in stock. Leave this out unless the "
                                  "person names it; the books use moving_average.")
    warehouse: str | None = Field(
        default=None, max_length=200, description="The warehouse name as stored.")
    inventory_account: str | None = Field(
        default=None, max_length=20, description="The inventory account number.")
    new_item: bool | None = Field(
        default=None, description="True adds as a new item when a similar name exists; false refuses if one exists.")
    code: str | None = Field(
        default=None, min_length=1, max_length=40,
        description="Item code, e.g. BLT-M8-030. AUTO for the next code. Leave out for none.")
    status: Literal["active", "blocked_buy", "blocked_sale", "blocked_all", "discontinued"] | None = Field(
        default=None, description="active, blocked_buy, blocked_sale, blocked_all or discontinued. Leave out for active.")
    lot_tracked: bool | None = Field(
        default=None, description="True to track lots of these goods.")
    lot_required_on: Literal["receipt", "issue", "both", "none"] | None = Field(
        default=None, description="receipt, issue, both or none: where a lot number is required.")
    serial_tracked: bool | None = Field(
        default=None, description="True to track a serial number for each unit.")
    shelf_life_days: int | None = Field(
        default=None, description="Days from receipt to expiry.")
    min_shelf_life_days: int | None = Field(
        default=None, description="Fewest days of shelf life a receipt should have.")

    @field_validator("name")
    @classmethod
    def _unquote(cls, v: str | None) -> str | None:
        from .core_contracts import _unquoted

        return _unquoted(v)

    @field_validator("lot_required_on")
    @classmethod
    def _lot_needs_tracked(cls, v: str | None, info: ValidationInfo) -> str | None:
        if v is not None and v != "none" and info.data.get("lot_tracked") is not True:
            raise ValueError("needs lot tracking.")
        return v

    @field_validator("shelf_life_days")
    @classmethod
    def _shelf_min(cls, v: int | None) -> int | None:
        if v is not None and v < 1:
            raise ValueError("must be 1 or more.")
        return v

    @field_validator("min_shelf_life_days")
    @classmethod
    def _min_shelf(cls, v: int | None, info: ValidationInfo) -> int | None:
        if v is not None and v < 0:
            raise ValueError("must be 0 or more.")
        shelf = info.data.get("shelf_life_days")
        if v is not None and shelf is not None and v > shelf:
            raise ValueError("must not be above shelf life.")
        return v

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Adding an item posts nothing, so it takes no date."""
        return True


def _item_kind_unit(inp: AddItem) -> tuple[str, str]:
    """The resolved kind and unit: missing values become their standard defaults. The input stays None when not
    sent; the preview and the commit both call this."""
    kind = inp.kind if inp.kind is not None else "service"
    unit = inp.unit if inp.unit is not None else "each"
    return kind, unit


def _status_words(status: str) -> str:
    return {"active": "active", "blocked_buy": "blocked for buying",
            "blocked_sale": "blocked for sale", "blocked_all": "blocked for buying and selling",
            "discontinued": "discontinued"}.get(status, status)


def _lots_words(tracked: bool, required: str) -> str:
    if not tracked:
        return "not tracked"
    if required == "receipt":
        return "tracked, required on receipt"
    if required == "issue":
        return "tracked, required on issue"
    if required == "both":
        return "tracked, required on receipt and issue"
    return "tracked"


def _days_text(days: int) -> str:
    return f"{days} day" if days == 1 else f"{days} days"


def _existing_code_folds(ctx: Ctx) -> set[str]:
    out = set()
    for r in ctx.conn.execute(select(m.item).where(m.item.c.company_id == ctx.company_id)).mappings():
        try:
            code = r["code"]
        except (KeyError, AttributeError):
            continue
        if code:
            out.add(code.casefold())
    return out


def item_plan(ctx: Ctx, inp: AddItem, *, caller: str) -> dict | None:
    """An exact duplicate refused; a near name is shown on the card. Missing kind and unit default.

    ``caller`` names the plugin whose card runs this plan. The base plan calls no service, so every caller
    shares it; the stock plan passes the name to the stock calls.
    """
    from .core_contracts import say

    rows = [dict(r) for r in ctx.conn.execute(select(m.item).where(m.item.c.company_id == ctx.company_id)).mappings()]
    same = [r for r in rows if _same_name(inp.name, r["name"], True)]
    if same:
        raise Refusal(say("item_exists", name=same[0]["name"]), "item_exists")
    near = (_near(rows, inp.name, plural=True) or [None])[0]
    if near is not None and inp.new_item is False:
        raise Refusal(say("item_exists", name=near["name"]), "item_exists")
    if inp.code is not None and inp.code != "AUTO":
        folds = {(r.get("code") or "").casefold() for r in rows if r.get("code")}
        ensure_unique_code(inp.code, lambda c: c.casefold() in folds,
                           f"{inp.code} is already an item code.")
    kind, _unit = _item_kind_unit(inp)
    stock_only = any(v is not None for v in (inp.valuation_method, inp.warehouse, inp.inventory_account))
    stock_only = stock_only or inp.lot_tracked is True or inp.lot_required_on not in (None, "none")
    stock_only = stock_only or inp.serial_tracked is True
    stock_only = stock_only or inp.shelf_life_days is not None or inp.min_shelf_life_days is not None
    if kind == "service" and stock_only:
        raise Refusal("A valuation method and warehouse apply only to goods kept in stock.",
                      "stock_fields_for_service")
    if inp.price is None:
        raise Refusal(say("item_price_missing", name=inp.name), "item_price_missing", field="price")
    return near


def _item_plan(ctx: Ctx, inp: AddItem) -> dict | None:
    """The core card's own base plan, kept for the re-export in core_contracts."""
    return item_plan(ctx, inp, caller="core")


def _stock_setup_call(ctx: Ctx, name: str, args: dict, caller: str = "core") -> dict:
    """Stock owns its tables and authority; the caller consumes only its declared setup services."""
    try:
        return call_service(ctx, caller, "stock." + name, args)
    except Refusal as rf:
        if rf.code == "plugin_not_enabled":
            raise Refusal("Keeping stock isn't switched on in these books.", rf.code) from None
        if name == "preview_create_warehouse" and rf.code == "account_ambiguous":
            # Stock's refs are account numbers. Bind the consumer field, then
            # resolve its number to a company-scoped core id before the next call.
            data = {**rf.data, "field": "inventory_account"}
            raise Refusal(rf.message, rf.code, rf.options, rf.capability, **data) from None
        raise


def item_stock_plan(ctx: Ctx, inp: AddItem, *, caller: str) -> dict | None:
    """The stock half of the plan: the warehouse, the valuation check and their read set. The stock calls run
    as ``caller``, the plugin whose card runs this plan."""
    kind, _unit = _item_kind_unit(inp)
    if kind != "stock":
        return None
    warehouses = _stock_setup_call(ctx, "list_warehouses", {}, caller)["warehouses"]
    if inp.valuation_method is None:
        raise Refusal("How should these goods be valued? FIFO uses the oldest stock's cost first; moving average "
                      "uses the average cost of the stock on hand.", "valuation_method_missing",
                      options=["FIFO", "Moving average"], field="valuation_method",
                      choices=[{"label": "FIFO", "ref": "fifo"},
                               {"label": "Moving average", "ref": "moving_average"}])
    chosen = None
    if inp.warehouse is not None:
        chosen = next((row for row in warehouses if _norm(row["name"]) == _norm(inp.warehouse)), None)
        if chosen is None and (warehouses or _norm(inp.warehouse) != _norm("Main Warehouse")):
            choices = [{"label": row["name"], "ref": row["name"]} for row in warehouses] or [
                {"label": "Create Main Warehouse", "ref": "Main Warehouse"}]
            raise Refusal("Which warehouse should this item use?", "warehouse_unknown",
                          options=[c["label"] for c in choices], field="warehouse", choices=choices)
    elif len(warehouses) == 1:
        chosen = warehouses[0]
    elif len(warehouses) > 1:
        choices = [{"label": row["name"], "ref": row["name"]} for row in warehouses]
        raise Refusal("Which warehouse should this item use?", "warehouse_ambiguous",
                      options=[c["label"] for c in choices], field="warehouse", choices=choices)
    create = None
    read_set = []
    if chosen is None:
        args = {"name": "Main Warehouse", "company_default": True}
        if inp.inventory_account is not None:
            account = ctx.conn.execute(select(m.account).where(
                m.account.c.company_id == ctx.company_id,
                m.account.c.number == inp.inventory_account)).mappings().first()
            if account is None:
                # Reuse the producer's current account choices. Even if just one
                # remains, ask it explicitly rather than replacing the stale choice.
                available = _stock_setup_call(ctx, "preview_create_warehouse", args, caller)["account"]
                label = f"{available['number']} {available['name']}"
                raise Refusal("Choose an inventory account from these books.", "account_unknown",
                              options=[label], field="inventory_account",
                              choices=[{"label": label, "ref": available["number"]}])
            args["account"] = account["id"]
        create = _stock_setup_call(ctx, "preview_create_warehouse", args, caller)
        read_set.extend(create["read_set"])
    elif inp.inventory_account is not None:
        raise Refusal("An existing warehouse already has its inventory account.", "warehouse_account_fixed")
    stock_args = {"method": inp.valuation_method}
    if chosen is not None:
        stock_args["default_warehouse"] = chosen["warehouse"]
    checked = _stock_setup_call(ctx, "preview_make_stock_item", stock_args, caller)
    read_set.extend(checked["read_set"])
    return {"warehouse": chosen, "create": create, "method": checked["method"], "read_set": read_set}


# The valuation method a stock item takes when none is sent: the books keep no default method of their own.
STANDARD_METHOD = "moving_average"


def _with_method(inp: AddItem) -> AddItem:
    """The card's input with a stock item's missing valuation method filled in with the standard one. A service
    item gains none, so the stock-only check still sees only what was sent."""
    kind, _unit = _item_kind_unit(inp)
    if kind != "stock" or inp.valuation_method is not None:
        return inp
    return inp.model_copy(update={"valuation_method": STANDARD_METHOD})


def _item_stock_plan(ctx: Ctx, inp: AddItem) -> dict | None:
    """The core card's own stock plan, kept for the re-export in core_contracts: a missing valuation method
    takes the standard one, which the card lists under filled_in."""
    return item_stock_plan(ctx, _with_method(inp), caller="core")


def preview_add_item(ctx: Ctx, inp: AddItem) -> Preview:
    from .core_contracts import NOTHING_POSTED

    near = _item_plan(ctx, inp)
    stock = _item_stock_plan(ctx, inp)
    kind, unit = _item_kind_unit(inp)
    peeked = None
    if inp.code == "AUTO":
        folds = _existing_code_folds(ctx)
        peeked = peek_code(ctx, "ITEM", lambda c: c.casefold() in folds)
    sh = Shown(ctx.currency)
    sh.line("Item", inp.name)
    sh.line("Kind", "goods kept in stock" if stock else "a service, not kept in stock")
    sh.line("Unit", unit)
    sh.line("Selling price", f"{sh.unit_price(inp.price)} {ctx.currency} per {unit}")
    if stock:
        sh.line("Valuation method", "FIFO" if stock["method"] == "fifo" else "Moving average")
        if stock["create"]:
            new = stock["create"]
            sh.line("Warehouse", f"Create {new['name']} as the company's default warehouse")
            sh.line("Inventory account", f"{new['account']['number']} {new['account']['name']}")
        else:
            sh.line("Warehouse", stock["warehouse"]["name"])
        sh.book("Stock: none yet. Receive or count stock to add some.")
    if inp.code is not None:
        if inp.code == "AUTO":
            sh.line("Code", f"{peeked} (the next item code)")
        else:
            sh.line("Code", inp.code)
    if inp.status is not None:
        sh.line("Status", _status_words(inp.status))
    if inp.lot_tracked is not None or inp.lot_required_on is not None:
        tracked = inp.lot_tracked if inp.lot_tracked is not None else False
        required = inp.lot_required_on if inp.lot_required_on is not None else "none"
        sh.line("Lots", _lots_words(tracked, required))
    if inp.serial_tracked is not None:
        sh.line("Serial numbers", "tracked" if inp.serial_tracked else "not tracked")
    if inp.shelf_life_days is not None:
        sh.line("Shelf life", _days_text(inp.shelf_life_days))
    if inp.min_shelf_life_days is not None:
        sh.line("Minimum shelf life at receipt", _days_text(inp.min_shelf_life_days))
    if near is not None:
        sh.warning(f"{near['name']} is already an item; this adds {inp.name} as another one.")
    if inp.unit is None:
        sh.filled("unit", unit, "standard",
                  f"{unit}: you did not send unit, and the standard value is {unit}.")
    if inp.kind is None:
        sh.filled("kind", kind, "standard",
                  f"{kind}: you did not send kind, and the standard value is {kind}.")
    if stock is not None and inp.valuation_method is None:
        sh.filled("valuation_method", stock["method"], "standard",
                  f"{stock['method']}: you did not send valuation_method, and the standard value is "
                  f"{stock['method']}.")
    if stock is not None and inp.warehouse is None:
        name = stock["create"]["name"] if stock["create"] else stock["warehouse"]["name"]
        sh.filled("warehouse", name, "only_one",
                  f"{name}: you did not name a warehouse, and it is the only one.")
    sh.book(NOTHING_POSTED)
    sh.title("Add an item")
    old_token = state_token(inp.name, unit, inp.price, near and near["id"], kind,
                            json.dumps(stock, sort_keys=True))
    new_sent = any(v is not None for v in (inp.code, inp.status, inp.lot_tracked, inp.lot_required_on,
                                           inp.serial_tracked, inp.shelf_life_days, inp.min_shelf_life_days))
    if not new_sent:
        return Preview(sh.card(), old_token)
    return Preview(sh.card(), state_token(inp.name, unit, inp.price, near and near["id"], kind,
                                          json.dumps(stock, sort_keys=True), inp.code, peeked, inp.status,
                                          inp.lot_tracked, inp.lot_required_on, inp.serial_tracked,
                                          inp.shelf_life_days, inp.min_shelf_life_days))


def read_set_add_item(ctx: Ctx, inp: AddItem) -> list[tuple[str, str]]:
    stock = _item_stock_plan(ctx, inp)
    return [("company", ctx.company_id)] + ([tuple(row) for row in stock["read_set"]] if stock else [])


def commit_add_item(ctx: Ctx, inp: AddItem, key: str) -> Result:
    _item_plan(ctx, inp)
    stock = _item_stock_plan(ctx, inp)  # approval already recomputed the same plan/token under the company lock
    kind, unit = _item_kind_unit(inp)
    if inp.code == "AUTO":
        folds = _existing_code_folds(ctx)
        code = next_code(ctx, "ITEM", lambda c: c.casefold() in folds)
    else:
        code = inp.code
    status = inp.status if inp.status is not None else "active"
    lot_tracked = inp.lot_tracked if inp.lot_tracked is not None else False
    lot_required_on = inp.lot_required_on if inp.lot_required_on is not None else "none"
    serial_tracked = inp.serial_tracked if inp.serial_tracked is not None else False
    iid = create_item(ctx, inp.name, inp.price, unit, code=code, status=status,
                      lot_tracked=lot_tracked, lot_required_on=lot_required_on,
                      serial_tracked=serial_tracked, shelf_life_days=inp.shelf_life_days,
                      min_shelf_life_days=inp.min_shelf_life_days)
    if stock:
        if stock["create"]:
            new = stock["create"]
            warehouse = _stock_setup_call(ctx, "create_warehouse", {
                "name": new["name"], "account": new["account"]["account"],
                "company_default": new["company_default"]})["warehouse"]
        else:
            warehouse = stock["warehouse"]["warehouse"]
        _stock_setup_call(ctx, "make_stock_item", {
            "item": iid, "method": stock["method"], "default_warehouse": warehouse})
    detail = {"name": inp.name, "unit": unit, "price": str(inp.price), "kind": kind}
    if inp.code is not None:
        detail["code"] = code
    if inp.status is not None:
        detail["status"] = status
    if inp.lot_tracked is not None or inp.lot_required_on is not None:
        detail["lot_tracked"] = lot_tracked
        detail["lot_required_on"] = lot_required_on
    if inp.serial_tracked is not None:
        detail["serial_tracked"] = serial_tracked
    if inp.shelf_life_days is not None:
        detail["shelf_life_days"] = inp.shelf_life_days
    if inp.min_shelf_life_days is not None:
        detail["min_shelf_life_days"] = inp.min_shelf_life_days
    audit(ctx, "add_item", "item", iid, detail=detail)
    suffix = " Stock: none yet. Receive or count stock to add some." if stock else ""
    sh = Shown(ctx.currency)
    price = sh.unit_price(inp.price, "rate", inp.name)
    return Result(f"I added {inp.name} at {price} {ctx.currency} per {unit}." + suffix,
                  {"name": inp.name}, figures=[price], amounts=sh.amounts)


# --- change_item -------------------------------------------------------------------------------------

class ChangeItem(Input):
    item: Annotated[str, _mark("text")] = Field(min_length=1, max_length=200,
        description="The name of the item to change.")
    name: Annotated[str | None, _mark("text")] = Field(default=None, min_length=1, max_length=200,
        description="The new name, if changed.")
    new_item: bool | None = Field(
        default=None, description="True renames to a new item when a similar name exists; false refuses if one exists.")
    code: str | None = Field(
        default=None, min_length=1, max_length=40,
        description="Item code, e.g. BLT-M8-030. AUTO for the next code, if changed.")
    status: Literal["active", "blocked_buy", "blocked_sale", "blocked_all", "discontinued"] | None = Field(
        default=None, description="active, blocked_buy, blocked_sale, blocked_all or discontinued, if changed.")
    lot_tracked: bool | None = Field(
        default=None, description="True to track lots of these goods, if changed.")
    lot_required_on: Literal["receipt", "issue", "both", "none"] | None = Field(
        default=None, description="receipt, issue, both or none: where a lot number is required, if changed.")
    serial_tracked: bool | None = Field(
        default=None, description="True to track a serial number for each unit.")
    shelf_life_days: int | None = Field(
        default=None, description="Days from receipt to expiry, if changed.")
    min_shelf_life_days: int | None = Field(
        default=None, description="Fewest days of shelf life a receipt should have, if changed.")
    replaced_by: str | None = Field(
        default=None, min_length=1, max_length=200,
        description="The item that replaces this one. Sets discontinued.")

    @field_validator("name")
    @classmethod
    def _name(cls, value):
        from .core_contracts import _unquoted

        return _unquoted(value) if value is not None else None

    @field_validator("lot_required_on")
    @classmethod
    def _lot_needs_tracked(cls, v: str | None, info: ValidationInfo) -> str | None:
        if v is not None and v != "none" and info.data.get("lot_tracked") is False:
            raise ValueError("needs lot tracking.")
        return v

    @field_validator("shelf_life_days")
    @classmethod
    def _shelf_min(cls, v: int | None) -> int | None:
        if v is not None and v < 1:
            raise ValueError("must be 1 or more.")
        return v

    @field_validator("min_shelf_life_days")
    @classmethod
    def _min_shelf(cls, v: int | None, info: ValidationInfo) -> int | None:
        if v is not None and v < 0:
            raise ValueError("must be 0 or more.")
        shelf = info.data.get("shelf_life_days")
        if v is not None and shelf is not None and v > shelf:
            raise ValueError("must not be above shelf life.")
        return v

    @field_validator("replaced_by")
    @classmethod
    def _replaced_needs_discontinued(cls, v: str | None, info: ValidationInfo) -> str | None:
        if v is not None:
            status = info.data.get("status")
            if status is not None and status != "discontinued":
                raise ValueError("needs discontinued status.")
            if isinstance(v, str) and not v.strip():
                raise ValueError("a name must not be blank")
        return v

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def _item_display(item: dict) -> str:
    code = item.get("code")
    if code:
        return code
    return item.get("name") or ""


def _refuse_tracking_with_stock(ctx: Ctx, row: dict, marks: list[str]) -> None:
    """Refuses switching a tracking mark on while the item holds stock: the units already on hand came in with no
    serial number or lot, so the mark would claim what they do not carry. The core asks the stock plugin's on-hand
    read; with no stock plugin in these books, or an item it does not keep, the switch goes on as before."""
    if not marks:
        return
    try:
        held = call_service(ctx, "core", "stock.stock_on_hand", {"item": row["id"]})["warehouses"]
    except Refusal as rf:
        if rf.code in ("plugin_not_enabled", "not_stock_item"):
            return
        raise
    on_hand = sum((Decimal(w["qty"]) for w in held), Decimal(0))
    if on_hand > 0:
        qty = fmt_qty(on_hand)
        raise Refusal(f"{row['name']} has {qty} on hand, so it cannot start tracking {' and '.join(marks)}. "
                      "Move or count the stock out first.", "tracking_with_stock", item=row["name"], on_hand=qty)


def _change_item_plan(ctx: Ctx, inp: ChangeItem) -> tuple[dict, dict, dict | None, dict | None]:
    """The item row, the changed columns with their new values, a near name for a rename, and the new
    replacement row when one is named. ``changes['code']`` is ``AUTO`` when the next code is wanted."""
    from .core_contracts import say

    row = find_item(ctx, inp.item)
    old_code = row.get("code")
    old_status = row.get("status") or "active"
    old_replaced = row.get("replaced_by")
    old_lot_tracked = row.get("lot_tracked") is True
    old_lot_required = row.get("lot_required_on") or "none"
    old_serial = row.get("serial_tracked") is True
    old_shelf = row.get("shelf_life_days")
    old_min = row.get("min_shelf_life_days")
    old_kind = row.get("kind") or "service"
    sent = (inp.name, inp.code, inp.status, inp.lot_tracked, inp.lot_required_on,
            inp.serial_tracked, inp.shelf_life_days, inp.min_shelf_life_days, inp.replaced_by)
    if not any(v is not None for v in sent):
        raise Refusal(say("change_missing"), "change_missing")
    changes: dict = {}
    near = None
    if inp.name is not None and inp.name != row["name"]:
        rows = [dict(r) for r in ctx.conn.execute(select(m.item).where(
            m.item.c.company_id == ctx.company_id)).mappings()]
        rows = [r for r in rows if r["id"] != row["id"]]
        same = [r for r in rows if _same_name(inp.name, r["name"], True)]
        if same:
            raise Refusal(say("item_exists", name=same[0]["name"]), "item_exists")
        found = _near(rows, inp.name, plural=True)
        if found:
            r = found[0]
            if inp.new_item is False:
                raise Refusal(say("item_exists", name=r["name"]), "item_exists")
            near = r
        changes["name"] = inp.name
    if inp.code is not None:
        if inp.code == "AUTO":
            changes["code"] = "AUTO"
        elif inp.code != old_code:
            rows = [dict(r) for r in ctx.conn.execute(select(m.item).where(
                m.item.c.company_id == ctx.company_id)).mappings()]
            folds = {(r.get("code") or "").casefold() for r in rows
                     if r["id"] != row["id"] and r.get("code")}
            ensure_unique_code(inp.code, lambda c: c.casefold() in folds,
                               f"{inp.code} is already an item code.")
            changes["code"] = inp.code
    replacement = None
    if inp.replaced_by is not None:
        replacement = find_item(ctx, inp.replaced_by)
        item_display = old_code or row["name"]
        rep_display = replacement.get("code") or replacement["name"]
        if replacement["id"] == row["id"]:
            raise Refusal(f"{rep_display} is already replaced by {item_display}.", "replace_cycle")
        seen = {replacement["id"]}
        current = replacement
        while True:
            nxt_id = current.get("replaced_by")
            if not nxt_id:
                break
            if nxt_id == row["id"]:
                raise Refusal(f"{rep_display} is already replaced by {item_display}.", "replace_cycle")
            if nxt_id in seen:
                break
            seen.add(nxt_id)
            nxt = ctx.conn.execute(select(m.item).where(
                m.item.c.company_id == ctx.company_id, m.item.c.id == nxt_id)).mappings().first()
            if nxt is None:
                break
            current = dict(nxt)
    if inp.status is not None:
        new_status = inp.status
    elif inp.replaced_by is not None:
        new_status = "discontinued"
    else:
        new_status = old_status
    if inp.replaced_by is not None:
        new_replaced = replacement["id"] if replacement is not None else None
    elif new_status != "discontinued" and old_replaced is not None:
        new_replaced = None
    else:
        new_replaced = old_replaced
    if new_status != old_status:
        changes["status"] = new_status
    if new_replaced != old_replaced:
        changes["replaced_by"] = new_replaced
    new_lot_tracked = inp.lot_tracked if inp.lot_tracked is not None else old_lot_tracked
    new_lot_required = inp.lot_required_on if inp.lot_required_on is not None else old_lot_required
    new_serial = inp.serial_tracked if inp.serial_tracked is not None else old_serial
    new_shelf = inp.shelf_life_days if inp.shelf_life_days is not None else old_shelf
    new_min = inp.min_shelf_life_days if inp.min_shelf_life_days is not None else old_min
    if old_kind == "service" and (inp.lot_tracked is True or inp.lot_required_on not in (None, "none") or
                                  inp.serial_tracked is True or inp.shelf_life_days is not None or
                                  inp.min_shelf_life_days is not None):
        raise Refusal("A valuation method and warehouse apply only to goods kept in stock.",
                      "stock_fields_for_service")
    if (inp.lot_tracked is not None or inp.lot_required_on is not None) and new_lot_required != "none" \
            and new_lot_tracked is not True:
        raise Refusal("lot_required_on: needs lot tracking.", "invalid_field", field="lot_required_on")
    if (inp.shelf_life_days is not None or inp.min_shelf_life_days is not None) and new_min is not None \
            and new_shelf is not None and new_min > new_shelf:
        raise Refusal("min_shelf_life_days: must not be above shelf life.", "invalid_field",
                      field="min_shelf_life_days")
    _refuse_tracking_with_stock(ctx, row, [what for what, on in (("serial numbers", new_serial and not old_serial),
                                                                 ("lots", new_lot_tracked and not old_lot_tracked))
                                           if on])
    if new_lot_tracked != old_lot_tracked:
        changes["lot_tracked"] = new_lot_tracked
    if new_lot_required != old_lot_required:
        changes["lot_required_on"] = new_lot_required
    if new_serial != old_serial:
        changes["serial_tracked"] = new_serial
    if new_shelf != old_shelf:
        changes["shelf_life_days"] = new_shelf
    if new_min != old_min:
        changes["min_shelf_life_days"] = new_min
    return row, changes, near, replacement


def preview_change_item(ctx: Ctx, inp: ChangeItem) -> Preview:
    from .core_contracts import NOTHING_POSTED, say

    row, changes, near, replacement = _change_item_plan(ctx, inp)
    peeked = None
    if inp.code == "AUTO":
        folds = _existing_code_folds(ctx)
        peeked = peek_code(ctx, "ITEM", lambda c: c.casefold() in folds)
    sh = Shown(ctx.currency)
    sh.title(say("change_title", what="item"))
    sh.line(say("change_item_label"), row["name"])
    if "name" in changes:
        sh.line("Name", f"{row['name'] or say('change_none')} → {changes['name']}")
    if "code" in changes:
        old_display = row.get("code") or say("change_none")
        new_raw = changes["code"]
        if new_raw == "AUTO":
            new_display = f"{peeked} (the next item code)"
        else:
            new_display = new_raw
        sh.line("Code", f"{old_display} → {new_display}")
    if "status" in changes:
        old_display = _status_words(row.get("status") or "active")
        sh.line("Status", f"{old_display} → {_status_words(changes['status'])}")
    if "replaced_by" in changes:
        old_id = row.get("replaced_by")
        if old_id:
            old_row = ctx.conn.execute(select(m.item).where(
                m.item.c.company_id == ctx.company_id, m.item.c.id == old_id)).mappings().first()
            old_display = dict(old_row)["name"] if old_row is not None else say("change_none")
        else:
            old_display = say("change_none")
        new_id = changes["replaced_by"]
        if new_id:
            if replacement is not None and replacement["id"] == new_id:
                new_display = replacement["name"]
            else:
                new_row = ctx.conn.execute(select(m.item).where(
                    m.item.c.company_id == ctx.company_id, m.item.c.id == new_id)).mappings().first()
                new_display = dict(new_row)["name"] if new_row is not None else say("change_none")
        else:
            new_display = say("change_none")
        sh.line("Replaced by", f"{old_display} → {new_display}")
    if "lot_tracked" in changes or "lot_required_on" in changes:
        old_tracked = row.get("lot_tracked") is True
        old_required = row.get("lot_required_on") or "none"
        new_tracked = changes.get("lot_tracked", old_tracked)
        new_required = changes.get("lot_required_on", old_required)
        sh.line("Lots", f"{_lots_words(old_tracked, old_required)} → {_lots_words(new_tracked, new_required)}")
    if "serial_tracked" in changes:
        old_display = "tracked" if row.get("serial_tracked") is True else "not tracked"
        new_display = "tracked" if changes["serial_tracked"] else "not tracked"
        sh.line("Serial numbers", f"{old_display} → {new_display}")
    if "shelf_life_days" in changes:
        old_val = row.get("shelf_life_days")
        old_display = _days_text(old_val) if old_val is not None else say("change_none")
        new_val = changes["shelf_life_days"]
        new_display = _days_text(new_val) if new_val is not None else say("change_none")
        sh.line("Shelf life", f"{old_display} → {new_display}")
    if "min_shelf_life_days" in changes:
        old_val = row.get("min_shelf_life_days")
        old_display = _days_text(old_val) if old_val is not None else say("change_none")
        new_val = changes["min_shelf_life_days"]
        new_display = _days_text(new_val) if new_val is not None else say("change_none")
        sh.line("Minimum shelf life at receipt", f"{old_display} → {new_display}")
    if near is not None:
        sh.warning(f"{near['name']} is already an item; this renames {row['name']} to {inp.name} as another one.")
    sh.book(NOTHING_POSTED)
    if set(changes) <= {"name"}:
        return Preview(sh.card(), state_token(row["id"], json.dumps(changes, sort_keys=True),
                                              *(row[field] for field in changes)))
    return Preview(sh.card(), state_token(row["id"], json.dumps(changes, sort_keys=True),
                                          *(str(row.get(field)) for field in changes), peeked or "",
                                          inp.code, inp.status, inp.lot_tracked, inp.lot_required_on,
                                          inp.serial_tracked, inp.shelf_life_days, inp.min_shelf_life_days,
                                          inp.replaced_by))


def read_set_change_item(ctx: Ctx, inp: ChangeItem) -> list[tuple[str, str]]:
    row, _, _, _ = _change_item_plan(ctx, inp)
    out: list[tuple[str, str]] = [("item", row["id"])]
    if inp.code is not None:
        out.append(("company", ctx.company_id))
    return out


def commit_change_item(ctx: Ctx, inp: ChangeItem, key: str) -> Result:
    from .core_contracts import say

    row, changes, _, replacement = _change_item_plan(ctx, inp)
    if inp.code == "AUTO":
        folds = _existing_code_folds(ctx)
        taken_code: str | None = next_code(ctx, "ITEM", lambda c: c.casefold() in folds)
    else:
        taken_code = None
    new_name = changes.get("name", row["name"])
    if "code" in changes:
        new_code = taken_code if changes["code"] == "AUTO" else changes["code"]
    else:
        new_code = row.get("code")
    new_status = changes.get("status", row.get("status") or "active")
    new_replaced = changes.get("replaced_by", row.get("replaced_by"))
    new_lot_tracked = changes.get("lot_tracked", row.get("lot_tracked") is True)
    new_lot_required = changes.get("lot_required_on", row.get("lot_required_on") or "none")
    new_serial = changes.get("serial_tracked", row.get("serial_tracked") is True)
    new_shelf = changes.get("shelf_life_days", row.get("shelf_life_days"))
    new_min = changes.get("min_shelf_life_days", row.get("min_shelf_life_days"))
    if "code" in m.item.c:
        ctx.conn.execute(m.item.update().where(m.item.c.company_id == ctx.company_id,
            m.item.c.id == row["id"]).values(name=new_name, code=new_code, status=new_status,
                                             replaced_by=new_replaced, lot_tracked=new_lot_tracked,
                                             lot_required_on=new_lot_required, serial_tracked=new_serial,
                                             shelf_life_days=new_shelf, min_shelf_life_days=new_min))
    else:
        ctx.conn.execute(m.item.update().where(m.item.c.company_id == ctx.company_id,
            m.item.c.id == row["id"]).values(name=new_name))
    detail = {}
    for field, value in (("name", new_name), ("code", new_code), ("status", new_status),
                         ("replaced_by", new_replaced), ("lot_tracked", new_lot_tracked),
                         ("lot_required_on", new_lot_required), ("serial_tracked", new_serial),
                         ("shelf_life_days", new_shelf), ("min_shelf_life_days", new_min)):
        old = row.get(field) if field != "name" else row["name"]
        if field == "status" and old is None:
            old = "active"
        if field == "lot_tracked" or field == "serial_tracked":
            old = old is True
        if field == "lot_required_on" and old is None:
            old = "none"
        if value != old and field in changes:
            detail[field] = {"old": old, "new": value}
    if taken_code is not None and "code" in detail:
        detail["code"] = {"old": row.get("code"), "new": taken_code}
    audit(ctx, "change_item", "item", row["id"], detail=detail)
    return Result(say("change_done", what="item"), {"name": new_name})


# --- list_items --------------------------------------------------------------------------------------

class ListItems(ListMasters):
    query: str | None = Field(default=None, min_length=1, max_length=200,
                              description="Code or name to find.")


def list_items(ctx: Ctx, inp: ListItems) -> Result:
    from .core_contracts import say
    from .masters import master_page
    from .contracts import Amount
    from .units import company_units, own_units_words

    total, rows = master_page(ctx, "item", (inp.page - 1) * 25, 25, inp.name_filter,
                              inp.query if isinstance(inp, ListItems) else None)
    lines = []
    all_total = total
    has_filter = inp.name_filter is not None or (isinstance(inp, ListItems) and inp.query is not None)
    if total == 0 and has_filter:
        all_total, _ = master_page(ctx, "item", 0, 0)
    if total == 0 and all_total:
        shown_filter = inp.query if isinstance(inp, ListItems) and inp.query is not None else inp.name_filter
        lines.append(say("master_no_match", plural="items", name_filter=shown_filter))
        lines.append(say("master_all_one", what="item") if all_total == 1 else
                     say("master_all", count=all_total, plural="items"))
    elif total == 0:
        lines.append(say("no_records", what="item"))
    elif not rows:
        lines.append(say("master_empty_page", plural="items"))
    else:
        lines.append(say("master_page", plural_capitalised="Items", page=inp.page))
    lines.append(say("master_total", plural="items", count=total))
    amounts = []
    all_units = company_units(ctx) if rows else []
    for crow in rows:
        price = format(crow["standard_rate"], "f")
        amounts.append(Amount("rate", crow["name"], price, ctx.currency, kind="unit_price"))
        code = crow.get("code")
        status = crow.get("status") or "active"
        if not code and status == "active":
            lines.append(say("master_item", name=crow["name"], price=price, currency=ctx.currency,
                             unit=crow["unit"]) + own_units_words(ctx, crow, all_units))
            continue
        prefix = f"{code} {crow['name']}" if code else crow["name"]
        text = f"{prefix}: {price} {ctx.currency} per {crow['unit']}{own_units_words(ctx, crow, all_units)}"
        if status != "active":
            if status == "discontinued":
                rep_id = crow.get("replaced_by")
                if rep_id:
                    rep = ctx.conn.execute(select(m.item).where(
                        m.item.c.company_id == ctx.company_id, m.item.c.id == rep_id)).mappings().first()
                    if rep is not None:
                        rep = dict(rep)
                        rep_display = rep.get("code") or rep["name"]
                        text += f" (discontinued, replaced by {rep_display})"
                    else:
                        text += " (discontinued)"
                else:
                    text += " (discontinued)"
            elif status == "blocked_sale":
                text += " (blocked for sale)"
            elif status == "blocked_buy":
                text += " (blocked for buying)"
            elif status == "blocked_all":
                text += " (blocked for buying and selling)"
        lines.append(text)
    if not all_total:
        lines.append(say("master_add", article="an", what="item"))
    elif inp.page * 25 < total:
        lines.append(say("master_more", next_page=inp.page + 1, what="item"))
    return Result("\n".join(lines), {"count": total, "page": inp.page}, amounts=amounts)


# --- contracts ---------------------------------------------------------------------------------------

# its selling price is a money figure the books keep, shown on its card
ADD_ITEM = WriteContract("add_item", "core", "write",
              "Add a new item with a name, unit and selling price.",
              AddItem, preview=preview_add_item, commit=commit_add_item,
              find_by_operation_key=_committed, read_set=read_set_add_item,
              plain="add items", planned_name="adding an item", moves_money=False,
              amounts=("rate",),
              no_date_reason={"en": "adding an item posts nothing."}, policy_class="routine")


LIST_ITEMS = Contract("list_items", "core", "read", "List items and their stored prices, or find one by name. Request a page to see more.",
         ListItems, run=list_items, amounts=("rate",),
         plain="list items", planned_name="listing items")


CHANGE_ITEM = WriteContract("change_item", "core", "write",
        "Change the item.", ChangeItem,
        preview=preview_change_item, commit=commit_change_item,
        read_set=read_set_change_item, find_by_operation_key=_committed,
        plain="change items",
        planned_name="changing a item", moves_money=False,
        no_date_reason={"en": "changing a item posts nothing."}, policy_class="routine")


committed = _committed
item_kind_unit = _item_kind_unit
no_float = _no_float

"""Item and bin barcodes: stick a printed code on a stock item or a bin, remove a code, and resolve a scan.

One company holds one owner for each code: an item or a bin. Many codes may name
one item: a code for a single piece, a code for a box with its unit, a supplier
code. A code that a package holds is refused here for an item or a bin while the
warehouse plugin is on, so one code never names a package and an item or a bin.
A scan matches the stored text exactly after trimming, nothing else.
"""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from typing import Literal

from pydantic import Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from erpclaw_core import masters, units
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.plugins import call_service
from erpclaw_core.text import same_text

from . import service as s
from .bins import CODE_MAX, _bins, find_bin, reserved_code
from .tables import barcode, warehouse
from .tables import bin as bin_table

ADD_NAME = "add_barcode"
REMOVE_NAME = "remove_barcode"
PACKAGE_SERVICE = "warehouse.package_by_barcode"
NOTHING_POSTED = "Nothing is posted."

GS1_LENGTHS = {"EAN-13": 13, "EAN-8": 8, "UPC-A": 12}
Kind = Literal["EAN-13", "EAN-8", "UPC-A", "CODE-39", "plain"]

CODE39_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 -.$/+%")


def _has_control(text: str) -> bool:
    return any(ord(c) < 32 or ord(c) == 127 for c in text)


def _digits(code: str) -> bool:
    return code.isascii() and code.isdigit()


def gs1_check_digit(payload: str) -> str:
    """The GS1 check digit of the digits before it: weights 3 and 1, from the right."""
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(payload)))
    return str(-total % 10)


def detect_kind(code: str) -> str:
    """The kind read from the code: 13 digits EAN-13, 12 UPC-A, 8 EAN-8, else plain."""
    if _digits(code):
        return {13: "EAN-13", 12: "UPC-A", 8: "EAN-8"}.get(len(code), "plain")
    return "plain"


def check_code(kind: str, code: str) -> None:
    """Refuse a code that its kind does not allow. Blank and control characters
    are refused for every kind."""
    if not code or not code.strip():
        raise Refusal("A barcode cannot be blank.", "barcode_bad_chars", field="code")
    if _has_control(code):
        raise Refusal(f"{code} cannot be a barcode: it holds a control character.",
                      "barcode_bad_chars", field="code")
    if kind in GS1_LENGTHS:
        want = GS1_LENGTHS[kind]
        if not _digits(code):
            raise Refusal(f"{code} is not a valid {kind} code: it must hold digits only.",
                          "barcode_bad_check", field="code")
        if len(code) != want:
            raise Refusal(f"{code} is not a valid {kind} code: it must be {want} digits long.",
                          "barcode_bad_check", field="code")
        expected = gs1_check_digit(code[:-1])
        if code[-1] != expected:
            raise Refusal(f"{code} is not a valid {kind} code: its check digit should be {expected}.",
                          "barcode_bad_check", field="code")
    elif kind == "CODE-39" and not set(code) <= CODE39_CHARS:
        raise Refusal(f"{code} is not a valid CODE-39 code: it may hold capital letters, digits, "
                      "spaces and -.$/+% only.", "barcode_bad_chars", field="code")


def _barcode_row(ctx: Ctx, code: str) -> dict | None:
    row = ctx.conn.execute(select(barcode).where(
        barcode.c.company_id == ctx.company_id, barcode.c.code == code)).mappings().first()
    return None if row is None else dict(row)


def _item_name(ctx: Ctx, item_id: str) -> str:
    row = ctx.conn.execute(select(m.item.c.name).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id == item_id)).scalar_one_or_none()
    return row or ""


def _owner_name(ctx: Ctx, row: dict) -> str:
    """What a barcode row names, in words: its item's name, or "bin B1 in Main Warehouse"."""
    if row["bin_id"] is not None:
        found = _bin_of(ctx, row["bin_id"])
        return f"bin {found['code']} in {found['warehouse_name']}"
    return _item_name(ctx, row["item_id"])


def _unit_plan(ctx: Ctx, item: dict, said: str | None) -> tuple[str | None, str | None]:
    """The stored unit name and the card's conversion note, or (None, None) when
    the code names no unit. The unit must be one of the item's category: an
    unknown name or a name outside the category is refused with the unit codes."""
    if said is None:
        return None, None
    name = said.strip()
    if not name:
        raise Refusal("A barcode unit cannot be blank.", "barcode_bad_chars", field="unit")
    if _has_control(name):
        raise Refusal(f"{name} cannot be a barcode unit: it holds a control character.",
                      "barcode_bad_chars", field="unit")
    converted = units.stock_quantity(ctx, item, Decimal(1), name)
    stored = masters._match(units._company_units(ctx), name, "unit", plural=True)["name"]
    factor = format(converted.factor.normalize(), "f")
    return stored, f"1 {stored} = {factor} {converted.stock_unit}"


def resolve_barcode(ctx: Ctx, text: str, field: str | None = None) -> dict:
    """The item and unit for a scanned code. The text matches exactly after
    trimming, nothing else. No match is refused as unknown; a bin's code names
    no item, so it is refused as a mismatch, with `field` when one is given."""
    code = text.strip()
    row = _barcode_row(ctx, code) if code else None
    if row is None:
        raise Refusal(f"No barcode {code} is in these books.", "scan_unknown")
    if row["bin_id"] is not None:
        found = _bin_of(ctx, row["bin_id"])
        where = {} if field is None else {"field": field}
        raise Refusal(f"Scan {code} is bin {found['code']} of {found['warehouse_name']}, not an item.",
                      "scan_mismatch", **where)
    item = ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id == row["item_id"])).mappings().first()
    if item is None:
        raise Refusal(f"No barcode {code} is in these books.", "scan_unknown")
    return {"item": dict(item), "bin": None, "unit": row["unit"], "code": row["code"], "kind": row["kind"]}


def code_owner(ctx: Ctx, text: str) -> dict:
    """What a scanned code names, for another plugin: a bin's code its bin
    (and no item), any other code its item and unit through the item lookup.
    The text matches exactly after trimming, nothing else."""
    code = text.strip()
    row = _barcode_row(ctx, code) if code else None
    if row is not None and row["bin_id"] is not None:
        return {"item": None, "bin": _bin_of(ctx, row["bin_id"]), "unit": None, "code": row["code"],
                "kind": row["kind"]}
    return resolve_barcode(ctx, text)


def _bin_of(ctx: Ctx, bin_id: str) -> dict:
    """A bin's id, code and warehouse (id and name), for a bin's barcode."""
    found = ctx.conn.execute(select(bin_table.c.id, bin_table.c.code, bin_table.c.warehouse_id,
                                    warehouse.c.name).join(warehouse, warehouse.c.id == bin_table.c.warehouse_id).where(
        bin_table.c.company_id == ctx.company_id, bin_table.c.id == bin_id)).mappings().one()
    return {"bin": found["id"], "code": found["code"], "warehouse": found["warehouse_id"],
            "warehouse_name": found["name"]}


def item_codes(ctx: Ctx, item_id: str) -> list[dict]:
    """An item's barcodes, the first added first: each code with its kind and unit (none for a piece code)."""
    rows = ctx.conn.execute(select(barcode.c.code, barcode.c.kind, barcode.c.unit).where(
        barcode.c.company_id == ctx.company_id, barcode.c.item_id == item_id).order_by(
        barcode.c.created_at, barcode.c.code)).mappings()
    return [{"code": r["code"], "kind": r["kind"], "unit": r["unit"]} for r in rows]


def _same_unit(ctx: Ctx, said: str, name: str) -> bool:
    """Whether a line's unit names the unit `name`: the stored name, or a name
    the company's units resolve to it (a plural, another case)."""
    if said == name:
        return True
    try:
        return masters._match(units._company_units(ctx), said, "unit", plural=True)["name"] == name
    except Refusal:
        return False


def scan_line(ctx: Ctx, scan: str, item_row: dict | None, unit: str | None, field: str) -> dict:
    """One stock line with a scan: the scan names the item and its unit. The
    caller passes the line's already resolved item row, or None when the line
    names no item, and the line's unit, or None. A piece code is in the item's
    stock unit. When the line's item or unit differs from the scan's, the line
    is refused as a mismatch, with `field`, as is a bin's code."""
    found = resolve_barcode(ctx, scan, field)
    item, code = found["item"], found["code"]
    if item_row is not None and item_row["id"] != item["id"]:
        raise Refusal(f"Scan {code} is {item['name']}, not {item_row['name']}.", "scan_mismatch", field=field)
    unit_of_scan = found["unit"]
    if unit is not None:
        expected = unit_of_scan if unit_of_scan is not None else item["unit"]
        said = unit.strip()
        if not _same_unit(ctx, said, expected):
            raise Refusal(f"Scan {code} is in {expected}, not {said}.", "scan_mismatch", field=field)
        unit_of_scan = expected
    return {"item": item_row if item_row is not None else item, "unit": unit_of_scan,
            "code": code, "kind": found["kind"]}


def _token(card_dict: dict, rows: list) -> str:
    return hashlib.sha256(json.dumps({"card": card_dict, "rows": rows}, sort_keys=True).encode()).hexdigest()


def _committed(ctx: Ctx, key: str, name: str) -> Result | None:
    outcome, approval = m.operation_outcome, m.approval
    raw = ctx.conn.execute(select(outcome.c.result_json).join(
        approval, approval.c.id == outcome.c.approval_id).where(
        outcome.c.company_id == ctx.company_id, outcome.c.key == key, outcome.c.status == "committed",
        approval.c.contract == name)).scalar_one_or_none()
    if raw is None:
        return None
    saved = json.loads(raw)
    return Result(saved.get("text") or "", saved.get("data") or {})


class AddBarcode(Input):
    code: str = Field(min_length=1, max_length=64,
                      description="The barcode as printed, e.g. 5901234123457.")
    item: str | None = Field(default=None, min_length=1, max_length=200,
                             description="The name of the stock item this code names. Left out for a bin's code.")
    bin: str | None = Field(default=None, min_length=1, max_length=40,
                            description="The code of the bin this code names, with its warehouse. Left out for an "
                            "item's code.")
    warehouse: str | None = Field(default=None, min_length=1, max_length=140,
                                  description="The warehouse of the bin. Left out for an item's code.")
    type: Kind | None = Field(default=None, description="EAN-13, EAN-8, UPC-A, CODE-39 or plain. "
                             "Left out, it is read from the code.")
    unit: str | None = Field(default=None, min_length=1, max_length=20,
                             description="A unit of the item category for a box code. Left out for a piece code "
                             "and for a bin's code.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def _target(inp: AddBarcode) -> str:
    """What the code is for: "item", or "bin" for a bin and its warehouse. Exactly one of the two."""
    item, place = inp.item is not None, inp.bin is not None or inp.warehouse is not None
    if item == place or (place and (inp.bin is None or inp.warehouse is None)):
        raise Refusal("Name an item, or a bin and its warehouse, not both.", "barcode_target", field="item")
    if place and inp.unit is not None:
        raise Refusal("A bin's barcode has no unit.", "barcode_target", field="unit")
    return "bin" if place else "item"


def _bin_code_checks(code: str) -> None:
    """A bin's code is read by every bin field, which stops at the bin code's length and keeps the word for stock in
    no bin."""
    if len(code) > CODE_MAX:
        raise Refusal(f"A bin's barcode has at most {CODE_MAX} characters, as a bin field reads no more; {code} has "
                      f"{len(code)}.", "bin_code_long", field="code")
    reserved_code(code)


def _plan_bin(ctx: Ctx, inp: AddBarcode, code: str) -> dict:
    """The bin a bin's code names, found as every bin field finds it, with its words "bin B1 in Main Warehouse". A
    code that is the code of another bin of that warehouse is refused, naming that bin: a bin field reads bin codes
    before bin barcodes, so the barcode would name that bin."""
    wh = masters._match(s.warehouses(ctx), inp.warehouse, "warehouse")
    found = find_bin(ctx, wh["id"], inp.bin)
    for other in _bins(ctx, wh["id"]):
        if other["id"] != found["id"] and same_text(other["code"], code):
            raise Refusal(f"{code} is already the code of bin {other['code']} in {wh['name']}.", "barcode_exists",
                          field="code")
    return {"id": found["id"], "code": found["code"], "name": f"bin {found['code']} in {wh['name']}"}


def _package_holding(ctx: Ctx, code: str) -> str | None:
    """The number of the package holding the code, through the warehouse plugin's declared read, or none. While
    that plugin is off, no package check runs and none is held here."""
    try:
        found = call_service(ctx, "stock", PACKAGE_SERVICE, {"code": code})
    except Refusal as exc:
        if exc.code == "plugin_not_enabled":
            return None
        raise
    return found["package"]


def _plan_add(ctx: Ctx, inp: AddBarcode) -> dict:
    """The code and its kind, whether the kind was read from the code, and what it
    names: the resolved item with the stored unit and the card's conversion note
    for it, or the bin."""
    target = _target(inp)
    code = inp.code.strip()
    kind = inp.type if inp.type is not None else detect_kind(code)
    plan = {"code": code, "kind": kind, "filled": inp.type is None, "item": None, "bin": None,
            "unit": None, "note": None}
    check_code(kind, code)
    if target == "bin":
        _bin_code_checks(code)
    existing = _barcode_row(ctx, code)
    if existing is not None:
        raise Refusal(f"{code} is already the barcode of {_owner_name(ctx, existing)}.", "barcode_exists",
                      field="code")
    package = _package_holding(ctx, code)
    if package is not None:
        raise Refusal(f"{code} is already the barcode of package {package}.", "barcode_exists",
                      field="code", package=package)
    if target == "bin":
        return {**plan, "bin": _plan_bin(ctx, inp, code)}
    item = masters.find_item(ctx, inp.item)
    if item["kind"] != "stock":
        raise Refusal(f"{item['name']} is not kept in stock, so it cannot hold a barcode.", "item_not_stock")
    stored_unit, note = _unit_plan(ctx, item, inp.unit)
    return {**plan, "item": item, "unit": stored_unit, "note": note}


def _add_rows(ctx: Ctx, plan: dict) -> list[tuple[str, str]]:
    """The rows an add card binds: the company and the item, or the bin, so a rename before the commit is caught."""
    if plan["bin"] is not None:
        return sorted({("company", ctx.company_id), ("stock_bin", plan["bin"]["id"])})
    return sorted({("company", ctx.company_id), ("item", plan["item"]["id"])})


def preview_add_barcode(ctx: Ctx, inp: AddBarcode) -> Preview:
    plan = _plan_add(ctx, inp)
    code, kind = plan["code"], plan["kind"]
    sh = Shown(ctx.currency)
    sh.title("Add a barcode")
    if plan["bin"] is not None:
        sh.line("Barcode", f"{code} ({kind}) for {plan['bin']['name']}")
    else:
        sh.line("Barcode", f"{code} ({kind})")
        sh.line("Item", plan["item"]["name"])
    if plan["unit"] is not None:
        sh.line("Unit", f"{plan['unit']} ({plan['note']})")
    sh.book(NOTHING_POSTED)
    if plan["filled"]:
        sh.filled("type", kind, "read_from_code", f"{kind}: read from the code.")
    card = sh.card()
    return Preview(card, _token(card.as_dict(), _add_rows(ctx, plan)))


def read_set_add_barcode(ctx: Ctx, inp: AddBarcode) -> list[tuple[str, str]]:
    return _add_rows(ctx, _plan_add(ctx, inp))


def commit_add_barcode(ctx: Ctx, inp: AddBarcode, key: str) -> Result:
    plan = _plan_add(ctx, inp)
    code, kind, place, item = plan["code"], plan["kind"], plan["bin"], plan["item"]
    bid = new_id()
    target = {"bin_id": place["id"]} if place is not None else {"item_id": item["id"], "unit": plan["unit"]}
    inserted = ctx.conn.execute(pg_insert(barcode).values(
        id=bid, company_id=ctx.company_id, code=code, kind=kind, created_at=now(), **target,
    ).on_conflict_do_nothing(constraint="uq_stock_barcode_code").returning(barcode.c.id)).first()
    name = place["name"] if place is not None else item["name"]
    if inserted is None:  # another approval took the code since the preview
        owner_row = _barcode_row(ctx, code)
        taken = _owner_name(ctx, owner_row) if owner_row else name
        raise Refusal(f"{code} is already the barcode of {taken}.", "barcode_exists", field="code")
    if place is not None:
        audit(ctx, ADD_NAME, "stock_barcode", bid, detail={"code": code, "kind": kind, "bin": name})
        return Result(f"Added barcode {code} to {name}.", {"code": code, "bin": name})
    audit(ctx, ADD_NAME, "stock_barcode", bid,
          detail={"code": code, "kind": kind, "item": name, "unit": plan["unit"]})
    return Result(f"Added barcode {code} to {name}.", {"code": code, "item": name})


def find_add_barcode(ctx: Ctx, key: str) -> Result | None:
    return _committed(ctx, key, ADD_NAME)


ADD_BARCODE = WriteContract(
    ADD_NAME, "stock", "write",
    "Add a barcode to a stock item, with its type and, for a box code, its unit; or to a bin of a warehouse. "
    "It posts nothing.",
    AddBarcode, preview=preview_add_barcode, commit=commit_add_barcode,
    find_by_operation_key=find_add_barcode, read_set=read_set_add_barcode,
    moves_money=False, no_date_reason={"en": "adding a barcode posts nothing."})


class RemoveBarcode(Input):
    code: str = Field(min_length=1, max_length=64,
                      description="The barcode to remove, e.g. 5901234123457.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def _plan_remove(ctx: Ctx, inp: RemoveBarcode) -> tuple[dict, dict]:
    """The barcode row and what it names: its item, or its bin (a bin's code names no item)."""
    code = inp.code.strip()
    row = _barcode_row(ctx, code) if code else None
    if row is None:
        raise Refusal(f"No barcode {code} is in these books.", "barcode_unknown", field="code")
    if row["bin_id"] is not None:
        found = _bin_of(ctx, row["bin_id"])
        return row, {"kind": "bin", "table": "stock_bin", "id": found["bin"],
                     "name": f"bin {found['code']} in {found['warehouse_name']}"}
    item = ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id == row["item_id"])).mappings().first()
    if item is None:
        raise Refusal(f"No barcode {code} is in these books.", "barcode_unknown", field="code")
    return row, {"kind": "item", "table": "item", "id": item["id"], "name": item["name"]}


def _remove_rows(ctx: Ctx, row: dict, owner: dict) -> list[tuple[str, str]]:
    return sorted({("company", ctx.company_id), (owner["table"], owner["id"]), ("stock_barcode", row["id"])})


def preview_remove_barcode(ctx: Ctx, inp: RemoveBarcode) -> Preview:
    row, owner = _plan_remove(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Remove a barcode")
    sh.line("Barcode", f"{row['code']} ({row['kind']})")
    sh.line("Item" if owner["kind"] == "item" else "Bin", owner["name"])
    sh.book(NOTHING_POSTED)
    card = sh.card()
    return Preview(card, _token(card.as_dict(), _remove_rows(ctx, row, owner)))


def read_set_remove_barcode(ctx: Ctx, inp: RemoveBarcode) -> list[tuple[str, str]]:
    row, owner = _plan_remove(ctx, inp)
    return _remove_rows(ctx, row, owner)


def commit_remove_barcode(ctx: Ctx, inp: RemoveBarcode, key: str) -> Result:
    row, owner = _plan_remove(ctx, inp)
    ctx.conn.execute(barcode.delete().where(
        barcode.c.company_id == ctx.company_id, barcode.c.id == row["id"]))
    audit(ctx, REMOVE_NAME, "stock_barcode", row["id"],
          detail={"code": row["code"], owner["kind"]: owner["name"]})
    return Result(f"Removed barcode {row['code']} from {owner['name']}.",
                  {"code": row["code"], owner["kind"]: owner["name"]})


def find_remove_barcode(ctx: Ctx, key: str) -> Result | None:
    return _committed(ctx, key, REMOVE_NAME)


REMOVE_BARCODE = WriteContract(
    REMOVE_NAME, "stock", "write",
    "Remove a barcode from its item or bin. It posts nothing.",
    RemoveBarcode, preview=preview_remove_barcode, commit=commit_remove_barcode,
    find_by_operation_key=find_remove_barcode, read_set=read_set_remove_barcode,
    moves_money=False, no_date_reason={"en": "removing a barcode posts nothing."})


CONTRACTS = [ADD_BARCODE, REMOVE_BARCODE]
SERVICES: list = []

DECLARES = {
    "tool_areas": {
        ADD_NAME: ToolPlace(area="stock_setup", place=70),
        REMOVE_NAME: ToolPlace(area="stock_setup", place=80),
    },
    "uses": ["warehouse.package_by_barcode?"],
}


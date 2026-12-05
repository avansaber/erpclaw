"""Item and bin barcodes: stick a printed code on a stock item, remove a code, and resolve a scan.

One company holds one owner for each code: an item or a bin. Many codes may name
one item: a code for a single piece, a code for a box with its unit, a supplier
code. A scan matches the stored text exactly after trimming, nothing else.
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

from .tables import barcode, warehouse
from .tables import bin as bin_table

ADD_NAME = "add_barcode"
REMOVE_NAME = "remove_barcode"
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


def resolve_barcode(ctx: Ctx, text: str) -> dict:
    """The item and unit for a scanned code. The text matches exactly after
    trimming, nothing else. No match is refused as unknown."""
    code = text.strip()
    row = _barcode_row(ctx, code) if code else None
    if row is None:
        raise Refusal(f"No barcode {code} is in these books.", "scan_unknown")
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
    is refused as a mismatch, with `field`."""
    found = resolve_barcode(ctx, scan)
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
    item: str = Field(min_length=1, max_length=200,
                      description="The name of the stock item this code names.")
    type: Kind | None = Field(default=None, description="EAN-13, EAN-8, UPC-A, CODE-39 or plain. "
                             "Left out, it is read from the code.")
    unit: str | None = Field(default=None, min_length=1, max_length=20,
                             description="A unit of the item category for a box code. Left out for a piece code.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def _plan_add(ctx: Ctx, inp: AddBarcode) -> tuple[dict, str, bool, str | None, str | None]:
    """The resolved item, the kind, whether the kind was read from the code, the
    stored unit and the card's conversion note for it."""
    code = inp.code.strip()
    kind = inp.type if inp.type is not None else detect_kind(code)
    filled = inp.type is None
    check_code(kind, code)
    existing = _barcode_row(ctx, code)
    if existing is not None:
        owner = _item_name(ctx, existing["item_id"])
        raise Refusal(f"{code} is already the barcode of {owner}.", "barcode_exists", field="code")
    item = masters.find_item(ctx, inp.item)
    if item["kind"] != "stock":
        raise Refusal(f"{item['name']} is not kept in stock, so it cannot hold a barcode.", "item_not_stock")
    stored_unit, note = _unit_plan(ctx, item, inp.unit)
    return item, kind, filled, stored_unit, note


def preview_add_barcode(ctx: Ctx, inp: AddBarcode) -> Preview:
    item, kind, filled, stored_unit, note = _plan_add(ctx, inp)
    code = inp.code.strip()
    sh = Shown(ctx.currency)
    sh.title("Add a barcode")
    sh.line("Barcode", f"{code} ({kind})")
    sh.line("Item", item["name"])
    if stored_unit is not None:
        sh.line("Unit", f"{stored_unit} ({note})")
    sh.book(NOTHING_POSTED)
    if filled:
        sh.filled("type", kind, "read_from_code", f"{kind}: read from the code.")
    card = sh.card()
    rows = sorted({("company", ctx.company_id), ("item", item["id"])})
    return Preview(card, _token(card.as_dict(), rows))


def read_set_add_barcode(ctx: Ctx, inp: AddBarcode) -> list[tuple[str, str]]:
    item = _plan_add(ctx, inp)[0]
    return sorted({("company", ctx.company_id), ("item", item["id"])})


def commit_add_barcode(ctx: Ctx, inp: AddBarcode, key: str) -> Result:
    item, kind, _, stored_unit, _ = _plan_add(ctx, inp)
    code = inp.code.strip()
    bid = new_id()
    inserted = ctx.conn.execute(pg_insert(barcode).values(
        id=bid, company_id=ctx.company_id, code=code, kind=kind,
        item_id=item["id"], unit=stored_unit, created_at=now(),
    ).on_conflict_do_nothing(constraint="uq_stock_barcode_code").returning(barcode.c.id)).first()
    if inserted is None:  # another approval took the code since the preview
        owner_row = _barcode_row(ctx, code)
        owner = _item_name(ctx, owner_row["item_id"]) if owner_row else item["name"]
        raise Refusal(f"{code} is already the barcode of {owner}.", "barcode_exists", field="code")
    audit(ctx, ADD_NAME, "stock_barcode", bid,
          detail={"code": code, "kind": kind, "item": item["name"], "unit": stored_unit})
    return Result(f"Added barcode {code} to {item['name']}.", {"code": code, "item": item["name"]})


def find_add_barcode(ctx: Ctx, key: str) -> Result | None:
    return _committed(ctx, key, ADD_NAME)


ADD_BARCODE = WriteContract(
    ADD_NAME, "stock", "write",
    "Add a barcode to a stock item, with its type and, for a box code, its unit. It posts nothing.",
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
}


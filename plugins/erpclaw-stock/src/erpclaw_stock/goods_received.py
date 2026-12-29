"""Goods-received planning and its public stock-owned contract.

The public boundary resolves owner names to company records. The guarded writer
requires its own approved card, and Core owns the transaction and outcome. A
line may carry a scan, a unit, a lot with its expiry, or serial numbers; each
resolves through the books' own rows, and a line with none of them behaves as
it always did. A line may name a bin of its warehouse to put the goods away
into, and the bin's quantity grows with the entry; with none, the goods go
into the item's default bin for the warehouse, as on a purchase receipt, or
stay unassigned when the item has none there.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import datetime as dt
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
import hashlib
import json
import re
from typing import Annotated, NamedTuple

from pydantic import BeforeValidator, Field
from sqlalchemy import column, select, table
from sqlalchemy.exc import OperationalError, ProgrammingError

from erpclaw_core import dialect, dimensions, integration, ledger, masters, models as m, payables, units
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import Amount, ApprovalNeeds, Input as ContractInput, Preview, Result, Shown, WriteContract
from erpclaw_core.core_contracts import say
from erpclaw_core.items import item_allows
from erpclaw_core.money import MoneyError, fmt_qty, quantize, to_amount
from erpclaw_core.numbering import next_number

from . import service as s, tables as t
from .barcodes import scan_line
from .bin_rule import LineBin, at_bin, follow
from .lots import Marks, find_lot_or_none, item_marks, resolve_receipt_lot
from .valuation import receipt_value

NAME = "record_goods_received"
VOUCHER = "stock_goods_received"


_SERVICE_EXTRAS = {"lot_id", "serial_id", "unit"} <= set(s.Move.__dataclass_fields__)
"""Whether the running stock service stores a move's lot, serial and unit itself. When it does, the moves carry
them and the service writes them; when it does not, this module writes what the books' columns hold, so the same
receipt runs on both."""


@dataclass(frozen=True)
class ReceiptLine:
    item_id: str
    quantity: object
    rate: object
    warehouse_id: str | None = None
    scan: str | None = None
    unit: str | None = None
    lot: str | None = None
    expiry: date | None = None
    serial: str | None = None
    first_serial: str | None = None
    serial_count: int | None = None
    bin: str | None = None


@dataclass(frozen=True)
class GoodsReceived:
    supplier_id: str
    lines: tuple[ReceiptLine, ...]
    posting_date: date
    settlement: str
    bank_account_id: str | None = None
    filled: tuple = field(default=())


@dataclass
class LinePlan:
    item: dict
    stock_item: dict
    warehouse: dict
    account: dict
    head: dict | None
    quantity: Decimal
    rate: Decimal
    value: Decimal
    source: ReceiptLine
    unit: str | None = None
    unit_qty: Decimal | None = None
    lot_id: str | None = None
    lot_number: str | None = None
    lot_expiry: date | None = None
    lot_new: bool = False
    lot_given: bool = False
    expiry_given: bool = False
    lot_peeked: str | None = None
    lot_warning: str | None = None
    shelf_days: int | None = None
    serials: tuple[str, ...] = ()
    bin: LineBin | None = None
    default: dict | None = None  # the item's default bin in the warehouse, when the line named no bin
    why: str | None = None  # why this warehouse, when none was named: only_one, item_default or company_default


@dataclass
class ReceiptPlan:
    request: GoodsReceived
    supplier: dict
    period: dict
    lines: list[LinePlan]
    accounts: dict[str, dict]
    counter: dict
    posting: list[ledger.Line]
    total: Decimal
    owed_after: Decimal | None
    read_set: list[tuple[str, str]]
    mode: str
    external: str | None
    codes: dict[str, str]


def _id(value: object, field: str) -> str:
    if not isinstance(value, str) or not value or value.strip() != value or len(value) > 36:
        raise Refusal(f"The {field} must be an engine-resolved record of these books.", "goods_received_input")
    return value


def _destination(ctx: Ctx, stock: dict, warehouse_id: str | None) -> tuple[dict, str | None]:
    """A receipt needs no existing holdings: named ID, item default, company default, question. With the
    warehouse, the reason it was taken when none was named: `only_one` (the books have one warehouse),
    `item_default` or `company_default`."""
    if warehouse_id is not None:
        return s.warehouse(ctx, _id(warehouse_id, "warehouse")), None
    warehouses = s.warehouses(ctx)
    if stock["default_warehouse_id"] is not None:
        why = "only_one" if len(warehouses) == 1 else "item_default"
        return s.warehouse(ctx, stock["default_warehouse_id"]), why
    default = next((row for row in warehouses if row["is_default"]), None)
    if default is not None:
        return default, "only_one" if len(warehouses) == 1 else "company_default"
    if not warehouses:
        raise Refusal("These books have no warehouses; add one before recording a delivery.", "no_warehouse")
    names = [row["name"] for row in warehouses]
    raise Refusal(f"Which warehouse received the goods: {'; '.join(names)}?", "warehouse_ambiguous",
                  options=names, field="warehouse")


# What the card says after "you did not name a warehouse, ", for each reason.
_WAREHOUSE_WORDS = {
    "only_one": "and it is the only one.",
    "item_default": "so the item's own warehouse is used.",
    "company_default": "so the default warehouse of the books is used.",
    "defaults": "so the default warehouse of each item is used.",
}


def _bank(ctx: Ctx, account_id: str | None) -> dict:
    if account_id is None:
        raise Refusal("Choose the bank or cash account this delivery was paid from.", "account_missing")
    row = ctx.conn.execute(select(m.account).where(m.account.c.company_id == ctx.company_id,
        m.account.c.id == _id(account_id, "paying account"))).mappings().first()
    if row is None or row["account_type"] not in ("bank", "cash") or row["is_group"]:
        raise Refusal("The delivery's paying account must be a bank or cash account of these books.",
                      "account_not_bank")
    if row["frozen"]:
        raise Refusal(f"{row['number']} {row['name']} is frozen.", "account_frozen")
    return dict(row)


def _value(value: Decimal, currency: str) -> Decimal:
    try:
        return to_amount(value, currency)
    except MoneyError as exc:
        raise Refusal(f"Those quantities and unit costs cannot form a goods-received posting: {exc}.",
                      "goods_received_value") from None


def _has_table(ctx: Ctx, name: str) -> bool:
    try:
        from sqlalchemy import inspect as sa_inspect

        return sa_inspect(ctx.conn).has_table(name)
    except Exception:
        return False


def _columns(ctx: Ctx, name: str) -> set[str]:
    try:
        from sqlalchemy import inspect as sa_inspect

        return {c["name"] for c in sa_inspect(ctx.conn).get_columns(name)}
    except Exception:
        return set()


def _convert_unit(ctx: Ctx, item: dict, quantity: Decimal, unit: str) -> Decimal:
    """The quantity in the item's stock unit. The money of a line never changes: the caller keeps quantity by
    rate in the line's own unit; only the stock quantity converts."""
    return units.stock_quantity(ctx, item, quantity, unit).stock_quantity


def _check_lot_allowed(item_name: str, marks: Marks, lot_no: str | None, expiry: date | None,
                       field_lot: str, field_expiry: str) -> None:
    """A lot or an expiry on an item with no lot mark is refused; without either there is nothing to refuse."""
    given = (lot_no or "").strip()
    if given == "" and expiry is None:
        return
    if not marks.tracked:
        if given:
            raise Refusal(f"{item_name} is not tracked by lot, so it takes no lot number ({given}).",
                          "lot_not_tracked", field=field_lot, item=item_name, lot=given)
        raise Refusal(f"{item_name} is not tracked by lot, so it takes no expiry date.",
                      "lot_not_tracked", field=field_expiry, item=item_name)


def _short_date(day: date) -> str:
    return f"{day.day} {day:%b %Y}"


def _shelf_warning(item: str, number: str, expiry: date | None, posting: date, least: int | None) -> str | None:
    if expiry is None or least is None:
        return None
    left = (expiry - posting).days
    if left >= (least or 0):
        return None
    return (f"Lot {number} of {item} expires on {_short_date(expiry)}, "
            f"{left} days after receipt, below the least {least} days.")


class PlannedLot(NamedTuple):
    lot_id: str | None
    number: str | None
    expiry: date | None
    warning: str | None
    filled_number: str | None
    filled_expiry: str | None
    new: bool
    peeked: str | None


def _peek_lot_value(ctx: Ctx, posting_date: date) -> tuple[str, int]:
    """The fiscal-year label and the next value of the lot series, read without taking anything: the card shows
    the numbers this gives, and the commit takes them. A missing series row starts at 1, as the numbering does."""
    period = ledger.open_period(ctx, posting_date)
    fy = ctx.conn.execute(select(m.fiscal_year.c.label).where(
        m.fiscal_year.c.id == period["fiscal_year_id"])).scalar_one()
    ns = m.number_series
    value = ctx.conn.execute(select(ns.c.next_value).where(
        ns.c.company_id == ctx.company_id, ns.c.series == "LOT", ns.c.fiscal_year == fy)).scalar_one_or_none()
    return fy, value or 1


def _plan_lot(ctx: Ctx, item_id: str, item_name: str, marks: Marks, lot_no: str | None,
              expiry: date | None, posting_date: date, n: int, peek: dict) -> PlannedLot:
    """The line's lot without writing: an existing row, or a new number — the owner's, or the next lot number
    when the line may go without one — with the shelf-life expiry filled in. `peek` gains the series position
    at the first number the card gives, so two lines never show one number."""
    field_lot, field_expiry = f"lines.{n}.lot", f"lines.{n}.expiry"
    given = (lot_no or "").strip()
    _check_lot_allowed(item_name, marks, given or None, expiry, field_lot, field_expiry)
    if not marks.tracked:
        return PlannedLot(None, None, None, None, None, None, False, None)
    if given:
        found = find_lot_or_none(ctx, item_id, given)
        if found is not None:
            if expiry is not None and found["expiry_date"] is not None and expiry != found["expiry_date"]:
                raise Refusal(f"Lot {found['number']} of {item_name} expires on "
                              f"{_short_date(found['expiry_date'])}, not {_short_date(expiry)}.",
                              "lot_expiry_differs", field=field_expiry, lot=found["number"])
            keep = found["expiry_date"] if found["expiry_date"] is not None else expiry
            return PlannedLot(found["id"], found["number"], keep,
                              _shelf_warning(item_name, found["number"], keep, posting_date, marks.min_days),
                              None, None, False, None)
        use_exp = expiry if expiry is not None else (
            posting_date + timedelta(days=marks.shelf_days) if marks.shelf_days else None)
        return PlannedLot(None, given, use_exp,
                          _shelf_warning(item_name, given, use_exp, posting_date, marks.min_days), None,
                          use_exp.isoformat() if expiry is None and use_exp is not None else None, True, None)
    if marks.required_on in ("receipt", "both"):
        raise Refusal(f"{item_name} needs a lot number on each receipt.", "lot_required",
                      field=field_lot, item=item_name)
    use_exp = expiry if expiry is not None else (
        posting_date + timedelta(days=marks.shelf_days) if marks.shelf_days else None)
    if "at" not in peek:
        fy, at = _peek_lot_value(ctx, posting_date)
        peek["fy"], peek["at"] = fy, at
    number = f"LOT-{peek['fy']}-{peek['at']:05d}"
    peek["at"] += 1
    return PlannedLot(None, number, use_exp,
                      _shelf_warning(item_name, number, use_exp, posting_date, marks.min_days), number,
                      use_exp.isoformat() if expiry is None and use_exp is not None else None, True, number)


def _ensure_lot(ctx: Ctx, item_id: str, item_name: str, number: str, expiry: date | None) -> dict:
    """The lot row, made when missing (a second receipt of the same new lot takes the same row); a lot that
    appeared meanwhile with another expiry is refused."""
    where = (t.lot.c.company_id == ctx.company_id) & (t.lot.c.item_id == item_id) & (
        t.lot.c.number == number)
    row = ctx.conn.execute(select(t.lot).where(where)).mappings().first()
    if row is None:
        ctx.conn.execute(dialect.insert_on_conflict_do_nothing(ctx, t.lot).values(
            id=new_id(), company_id=ctx.company_id, item_id=item_id,
            number=number, expiry_date=expiry, created_at=now()))
        row = ctx.conn.execute(select(t.lot).where(where)).mappings().one()
    row = dict(row)
    if expiry is not None and row["expiry_date"] is not None and expiry != row["expiry_date"]:
        raise Refusal(f"Lot {number} of {item_name} expires on {_short_date(row['expiry_date'])}, not "
                      f"{_short_date(expiry)}.", "lot_expiry_differs", lot=number)
    return row


_RUNS = re.compile(r"\d+")


def _serial_names(first: str, count: int, field: str) -> tuple[str, ...]:
    """The range's names from its first, adding one to its last run of digits and keeping its width: P-101,
    P-102, P-103; A-0099, A-0100. A first name with no digits is refused."""
    runs = list(_RUNS.finditer(first))
    if not runs:
        raise Refusal(f"Serial {first.strip()} has no digits to count from.", "serial_range_bad",
                      field=field, serial=first.strip())
    last = runs[-1]
    prefix, suffix = first[:last.start()], first[last.end():]
    width, start = last.end() - last.start(), int(last.group())
    return tuple(f"{prefix}{str(start + i).zfill(width)}{suffix}" for i in range(count))


def _serial_tracked(ctx: Ctx, item_id: str) -> bool:
    """Whether the item is tracked by serial number: false while the books have no mark column."""
    if "serial_tracked" not in _columns(ctx, "item"):
        return False
    it = table("item", column("id"), column("company_id"), column("serial_tracked"))
    try:
        row = ctx.conn.execute(select(it.c.serial_tracked).where(
            it.c.company_id == ctx.company_id, it.c.id == item_id)).scalar_one_or_none()
    except (OperationalError, ProgrammingError):
        return False
    return bool(row)


def _find_serial(ctx: Ctx, item_id: str, number: str) -> dict | None:
    """The item's serial row of that number, compared trimmed and without case, or none."""
    if not _has_table(ctx, "stock_serial"):
        return None
    want = number.strip().casefold()
    try:
        rows = ctx.conn.execute(select(t.serial).where(
            t.serial.c.company_id == ctx.company_id,
            t.serial.c.item_id == item_id)).mappings().all()
    except (OperationalError, ProgrammingError):
        return None
    for row in rows:
        if (row["number"] or "").strip().casefold() == want:
            return dict(row)
    return None


def _ensure_serial(ctx: Ctx, item_id: str, number: str) -> dict:
    """The item's serial row of that number, made when missing; a second receipt of the same new number takes
    the same row."""
    found = _find_serial(ctx, item_id, number)
    if found is not None:
        return found
    ctx.conn.execute(dialect.insert_on_conflict_do_nothing(ctx, t.serial).values(
        id=new_id(), company_id=ctx.company_id, item_id=item_id,
        number=number.strip(), created_at=now()))
    return _find_serial(ctx, item_id, number)


def _serial_entries(ctx: Ctx, serial_id: str) -> list[dict]:
    """Every entry of one serial, in sequence order: its own entries and the mirrors that reverse them, so a
    reversed receipt frees its numbers even where a mirror carries no serial."""
    if "serial_id" not in _columns(ctx, "stock_ledger_entry"):
        return []
    ent = table("stock_ledger_entry", column("id"), column("company_id"), column("item_id"),
                column("warehouse_id"), column("direction"), column("qty"), column("value"),
                column("posting_date"), column("seq"), column("line_no"), column("voucher_type"),
                column("voucher_id"), column("against_entry_id"), column("reverses_entry_id"),
                column("serial_id"))
    try:
        rows = ctx.conn.execute(select(ent).where(
            ent.c.company_id == ctx.company_id, ent.c.serial_id == serial_id
        ).order_by(ent.c.seq)).mappings().all()
        ids = [row["id"] for row in rows]
        mirrors = ctx.conn.execute(select(ent).where(
            ent.c.company_id == ctx.company_id, ent.c.reverses_entry_id.in_(ids)
        ).order_by(ent.c.seq)).mappings().all() if ids else []
    except (OperationalError, ProgrammingError):
        return []
    seen, out = set(), []
    for row in [*rows, *mirrors]:
        if row["id"] not in seen:
            seen.add(row["id"])
            out.append(dict(row))
    return out


def _live_serial_entries(entries: list[dict]) -> list[dict]:
    """The entries that count: a reversed entry and its mirror count as none."""
    mirrored = {entry["reverses_entry_id"] for entry in entries if entry["reverses_entry_id"] is not None}
    return [entry for entry in entries
            if entry["reverses_entry_id"] is None and entry["id"] not in mirrored]


def _serial_status_of(last: dict) -> str:
    if last["direction"] == "in":
        return "on_hand"
    if last["against_entry_id"] is not None:
        return "returned"
    if last["voucher_type"] in ("stock_write_off", "stock_count"):
        return "written_off"
    return "sold"


def _serial_state(ctx: Ctx, item_id: str, number: str) -> tuple[str, str, str | None, str | None, str | None]:
    """Where the serial stands, as (state, stored number, warehouse id, voucher type, voucher id), from its
    last live entry. States: fresh, on_hand, sold, written_off, returned."""
    found = _find_serial(ctx, item_id, number)
    if found is None:
        return "fresh", number.strip(), None, None, None
    live = _live_serial_entries(_serial_entries(ctx, found["id"]))
    if not live:
        return "fresh", found["number"], None, None, None
    last = live[-1]
    state = _serial_status_of(last)
    return state, found["number"], last["warehouse_id"] if state == "on_hand" else None, last["voucher_type"], \
        last["voucher_id"]


def _doc_number(ctx: Ctx, voucher_type: str, voucher_id: str) -> str:
    """The document's number for a refusal: through the number lookups the stock plugin declares, called through the
    registry, when one answers, else its id. A lookup that fails never replaces the refusal it names the document
    for."""
    pair = (voucher_type, voucher_id)
    try:
        from erpclaw_core.document_numbers import numbers_for

        return numbers_for(ctx, "stock", {pair}).get(pair, voucher_id)
    except Exception:  # noqa: BLE001 (the refusal stands; its document then shows its id)
        return voucher_id


def _check_serials_fresh(ctx: Ctx, item_id: str, item_name: str, names: tuple[str, ...], field: str) -> None:
    """Refuse each number that is on hand or that left stock before: a serial number is never used again."""
    for name in names:
        state, shown, where_id, voucher_type, voucher_id = _serial_state(ctx, item_id, name)
        if state == "fresh":
            continue
        if state == "on_hand":
            where = s.warehouse(ctx, where_id)["name"] if where_id else "stock"
            raise Refusal(f"{shown} is already in stock in {where}.", "serial_stock_on_hand",
                          field=field, serial=shown, warehouse=where)
        if state == "sold":
            label = _doc_number(ctx, voucher_type, voucher_id)
            raise Refusal(f"{shown} was sold on {label}; a serial number is never used again.", "serial_sold",
                          field=field, serial=shown, document=label)
        if state == "written_off":
            raise Refusal(f"{shown} was written off; a serial number is never used again.", "serial_used",
                          field=field, serial=shown)
        raise Refusal(f"{shown} was returned to the supplier; a serial number is never used again.",
                      "serial_used", field=field, serial=shown)


def _plan_serials(ctx: Ctx, item_id: str, item_name: str, line: ReceiptLine, stock_qty: Decimal, n: int,
                  seen: set[str]) -> tuple[str, ...]:
    """The line's serial numbers in receipt order, validated but not written: the mark; one unit for a single
    number; the range against the stock quantity; each number fresh and once per receipt. `seen` holds the
    receipt's normalized numbers so far."""
    field_single, field_first, field_count = f"lines.{n}.serial", f"lines.{n}.first_serial", \
        f"lines.{n}.serial_count"
    single = (line.serial or "").strip() or None
    first = (line.first_serial or "").strip() or None
    tracked = _serial_tracked(ctx, item_id)
    shown = single or first
    if (shown or "").strip() != "" and not tracked:
        at = field_single if single is not None else field_first
        raise Refusal(f"{item_name} is not tracked by serial number, so it takes none ({shown.strip()}).",
                      "serial_not_tracked", field=at, item=item_name, serial=shown.strip())
    if not tracked:
        return ()
    if single is None and first is None and line.serial_count is None:
        # A tracked item's line without any serial field is a plain receipt: the numbers stay optional here,
        # so stock held before the mark was set keeps arriving without them.
        return ()
    if single is not None and (first is not None or line.serial_count is not None):
        raise Refusal(f"Serial {single} is one unit: give either one serial or a first serial with its count, "
                      "not both.", "serial_quantity", field=field_single, serial=single)
    if single is not None:
        if stock_qty != 1:
            raise Refusal(f"Serial {single} is one unit: the quantity is 1, not {fmt_qty(stock_qty)}.",
                          "serial_quantity", field=field_single, serial=single, quantity=fmt_qty(stock_qty))
        names = (single,)
        at = field_single
    else:
        if first is None or line.serial_count is None:
            missing = field_count if first is not None else field_first
            raise Refusal(f"{item_name} is tracked by serial number: give the first serial with its count.",
                          "serial_count_mismatch", field=missing, item=item_name)
        count = line.serial_count
        if stock_qty != count:
            raise Refusal(f"{count} serials from {first} do not match the quantity {fmt_qty(stock_qty)}.",
                          "serial_count_mismatch", field=field_count, serial=first, count=str(count),
                          quantity=fmt_qty(stock_qty))
        names = _serial_names(first, count, field_first)
        at = field_first
    for name in names:
        if name.strip().casefold() in seen:
            raise Refusal(f"{name.strip()} is already on this receipt.", "serial_stock_on_hand",
                          field=at, serial=name.strip())
        _check_serials_fresh(ctx, item_id, item_name, (name,), at)
        seen.add(name.strip().casefold())
    return names


def _resolve_scan(ctx: Ctx, scan: str, said_item: str | None, said_unit: str | None, n: int,
                  ) -> tuple[dict, str | None]:
    """The scanned line's item row and unit: the line's named item first, then the scan through the barcode
    resolver, which refuses a scan the books do not hold and a scan that disagrees with the line."""
    field = f"lines.{n}.scan"
    item_row = None
    if said_item is not None:
        try:
            item_row = masters.find_item(ctx, said_item)
        except Refusal as error:
            error.data["field"] = f"lines.{n}.item"
            raise
    try:
        found = scan_line(ctx, scan, item_row, said_unit, field)
    except Refusal as error:
        if error.data.get("field") is None:
            error.data["field"] = field
        raise
    return found["item"], found["unit"]


def _grouped(qty: Decimal) -> str:
    """A quantity with thousands separators for a card ("10,000"), never a figure: the card's figures stay the
    line's rate and value only."""
    text = fmt_qty(qty)
    sign = "-" if text.startswith("-") else ""
    head, dot, tail = text.lstrip("-").partition(".")
    return f"{sign}{int(head or '0'):,}" + (f".{tail}" if dot else "")


def plan_goods_received(ctx: Ctx, request: GoodsReceived, *, lock: bool = False) -> ReceiptPlan:
    """One shared no-write plan; no number allocation, speculative FIFO moves or owner-name resolution."""
    # The one place a receipt line's bin is chosen; it reads the package's shared models, which are defined after
    # this module is imported.
    from .goods_in import apply_default_bin

    if not isinstance(request, GoodsReceived) or not isinstance(request.lines, (tuple, list)) or not 1 <= len(request.lines) <= 20:
        raise Refusal("A delivery needs one to twenty resolved stock lines.", "goods_received_input")
    if not isinstance(request.posting_date, date) or isinstance(request.posting_date, datetime):
        raise Refusal("A delivery needs its resolved posting date.", "goods_received_input")
    if request.settlement not in ("paid_now", "still_owed"):
        raise Refusal("Say whether this delivery was paid now or is still owed.", "goods_received_settlement")
    if request.settlement == "still_owed" and request.bank_account_id is not None:
        raise Refusal("A delivery still owed cannot also name a paying account.", "goods_received_settlement")
    supplier = payables.supplier(ctx, _id(request.supplier_id, "supplier"))
    period = dict(ledger.open_period(ctx, request.posting_date))
    counter = _bank(ctx, request.bank_account_id) if request.settlement == "paid_now" else payables.payable_account(ctx)
    accounts = {counter["id"]: counter}
    rows = {("company", ctx.company_id), ("party", supplier["id"]), ("fiscal_period", period["id"]),
            ("fiscal_year", period["fiscal_year_id"]), ("account", counter["id"])}
    planned = []
    serial_seen: set[str] = set()
    lot_peek: dict = {}
    # Receipt values depend on this line's quantity/rate, not on earlier receipt
    # lines. Real sequential FIFO/head updates happen once in commit below.
    with localcontext() as precision:
        precision.prec = 60
        debit_by_account = {}
        for n, line in enumerate(request.lines):
            if not isinstance(line, ReceiptLine):
                raise Refusal("A delivery line must be resolved by the engine.", "goods_received_input")
            item = ctx.conn.execute(select(m.item).where(m.item.c.company_id == ctx.company_id,
                m.item.c.id == _id(line.item_id, "item"))).mappings().first()
            if item is None or item["kind"] != "stock":
                raise Refusal("That delivery item is not a stock item of these books.", "item_not_stock")
            item = dict(item)
            stock = s.stock_item(ctx, item["id"])
            warehouse, why = _destination(ctx, stock, line.warehouse_id)
            account = s._inventory_account_row(ctx, warehouse["account_id"], warehouse["name"])
            head = s.head(ctx, item["id"], warehouse["id"], lock=lock)
            s.check_date(ctx, request.posting_date, head)
            quantity, rate = s.parse_qty(line.quantity), s.parse_qty(line.rate, "rate")
            value = _value(receipt_value(quantity, rate, ctx.currency), ctx.currency)
            if value == 0:
                raise Refusal(f"That receipt is worth less than {s.smallest_unit(ctx.currency)} at that rate.",
                              "receipt_below_minor_unit", unit=s.smallest_unit(ctx.currency))
            # A line with a unit states its quantity and rate in that unit; the value above never changes and
            # only the stock quantity converts.
            stock_qty, unit_qty = quantity, None
            if line.unit is not None:
                try:
                    stock_qty = _convert_unit(ctx, item, quantity, line.unit)
                except Refusal as error:
                    error.data["field"] = f"lines.{n}.unit"
                    raise
                unit_qty = quantity
            marks = item_marks(ctx, item["id"])
            lot = _plan_lot(ctx, item["id"], item["name"], marks, line.lot, line.expiry,
                            request.posting_date, n, lot_peek)
            serials = _plan_serials(ctx, item["id"], item["name"], line, stock_qty, n, serial_seen)
            put = apply_default_bin(ctx, item["id"], warehouse["id"], line.bin, field=f"lines.{n}.bin")
            rows.update(put.read_set)
            planned.append(LinePlan(item, stock, warehouse, account, head, stock_qty, rate, value, line,
                                    unit=line.unit, unit_qty=unit_qty, lot_id=lot.lot_id,
                                    lot_number=lot.number, lot_expiry=lot.expiry, lot_new=lot.new,
                                    lot_given=lot.filled_number is not None,
                                    expiry_given=lot.filled_expiry is not None, lot_peeked=lot.peeked,
                                    lot_warning=lot.warning, shelf_days=marks.shelf_days, serials=serials,
                                    bin=put.place, default=put.default, why=why))
            accounts[account["id"]] = account
            debit_by_account[account["id"]] = debit_by_account.get(account["id"], Decimal(0)) + value
            rows.update({("item", item["id"]), ("stock_item", stock["id"]),
                         ("stock_warehouse", warehouse["id"]), ("account", account["id"])})
            if head is not None:
                rows.add(("stock_head", head["id"]))
        total = _value(sum(debit_by_account.values(), Decimal(0)), ctx.currency)
        posting = [ledger.Line(account, debit=_value(value, ctx.currency)) for account, value in debit_by_account.items()]
        posting.append(ledger.Line(counter["id"], credit=total,
                                   party_id=supplier["id"] if request.settlement == "still_owed" else None))
        owed_after = None
        if request.settlement == "still_owed":
            items = payables.open_items(ctx, supplier["id"])
            rows.update(("supplier_payable", row["id"]) for row in items)
            # "Owed in total" is books money: each open item at its books figure, not at the figure of its bill.
            owed_after = sum((to_amount(row["functional_outstanding"], ctx.currency) for row in items), total)
    ledger.check_post(ctx, request.posting_date, VOUCHER, None, posting)
    mode, external = integration.system_of_record(ctx, "accounting")
    codes = {}
    if mode == "external":
        ids = list(accounts)
        codes = integration.account_codes(ctx, external, ids)
        rows.update(("account_map", key) for key in ctx.conn.execute(select(m.account_map.c.id).where(
            m.account_map.c.company_id == ctx.company_id, m.account_map.c.external_system == external,
            m.account_map.c.account_id.in_(ids))).scalars())
    return ReceiptPlan(request, supplier, period, planned, accounts, counter, posting, total, owed_after,
                       sorted(rows), mode, external, codes)


def preview_goods_received(ctx: Ctx, request: GoodsReceived) -> Preview:
    from .goods_in import PutAway, default_bin_row

    plan = plan_goods_received(ctx, request)
    sh = Shown(ctx.currency)
    sh.title("Record goods received")
    sh.line("Supplier", plan.supplier["name"])
    sh.line("Date", f"{request.posting_date.day} {request.posting_date:%b %Y}")
    for line in plan.lines:
        on_hand = Decimal(0) if line.head is None else line.head["qty"]
        into = line.warehouse["name"] if line.bin is None else f"bin {line.bin.code} of {line.warehouse['name']}"
        held = f"{fmt_qty(on_hand)} on hand now" if line.bin is None else \
            f"{fmt_qty(line.bin.qty)} in the bin, {fmt_qty(on_hand)} on hand now"
        if line.unit is None:
            sh.line(at_bin(line.item["name"], line.bin), f"{fmt_qty(line.quantity)} {line.item['unit']} at "
                    f"{sh.unit_price(line.rate)} {ctx.currency} per {line.item['unit']}; "
                    f"into {into} ({held}): {sh.amount(line.value)} {ctx.currency}")
        else:
            sh.line(at_bin(line.item["name"], line.bin), f"{fmt_qty(line.unit_qty)} {line.unit} "
                    f"({_grouped(line.quantity)} {line.item['unit']}) at "
                    f"{sh.unit_price(line.rate)} {ctx.currency} per {line.unit}; "
                    f"into {into} ({held}): {sh.amount(line.value)} {ctx.currency}")
        if line.default is not None:
            row = default_bin_row(line.item, PutAway(line.bin, line.default), line.quantity)
            sh.line(row["label"], row["value"])
        if line.lot_number is not None:
            parts = [f"{_grouped(line.quantity)} {line.item['unit']}"]
            if line.lot_new:
                parts.append("a new lot")
            if line.lot_expiry is not None:
                parts.append(f"expiring {_short_date(line.lot_expiry)}")
            sh.line(f"Lot {line.lot_number}", ", ".join(parts))
        if line.serials:
            shown = line.serials[0] if len(line.serials) == 1 else f"{line.serials[0]} to {line.serials[-1]}"
            sh.line("Serials", shown)
    sh.line("Total", f"{sh.amount(plan.total)} {ctx.currency}")
    sh.line("Settlement", f"Paid from {plan.counter['name']} ({plan.counter['number']})" if request.settlement == "paid_now"
            else f"Owed to {plan.supplier['name']}")
    if plan.owed_after is not None:
        sh.line("Total owed", f"{plan.supplier['name']} will be owed {sh.amount(plan.owed_after)} {ctx.currency} in total.")
    sh.line("Accounting destination", "ERPClaw general ledger" if plan.mode == "native" else
            f"{plan.external}: ERPClaw sub-ledger, with the journal staged for this system")
    for line in plan.posting:
        account = plan.accounts[line.account_id]
        mapped = f" (external account {plan.codes[line.account_id]})" if plan.mode == "external" else ""
        party = f" ({plan.supplier['name']})" if line.party_id else ""
        side, value = ("debit", line.debit) if line.debit else ("credit", line.credit)
        sh.book(f"{account['number']} {account['name']}{party}{mapped}: {side} {sh.amount(value)} {ctx.currency}")
    sh.warning(say("receipt_reversal_pointer"))
    for line in plan.lines:
        if line.lot_number is not None and line.lot_expiry is not None \
                and line.lot_expiry < request.posting_date:
            sh.warning(f"Lot {line.lot_number} expired on {_short_date(line.lot_expiry)}.")
        elif line.lot_warning is not None:
            sh.warning(line.lot_warning)
    for entry in getattr(request, "filled", ()):
        if entry["field"] == "warehouse":
            names = {line.warehouse["name"] for line in plan.lines}
            if len(names) != 1:
                continue
            name = next(iter(names))
            reasons = {line.why for line in plan.lines}
            why = next(iter(reasons)) if len(reasons) == 1 and None not in reasons else "defaults"
            sh.filled("warehouse", name, why, f"{name}: you did not name a warehouse, {_WAREHOUSE_WORDS[why]}")
        else:
            sh.filled(entry["field"], entry["value"], entry["why"], entry["text"])
    for n, line in enumerate(plan.lines):
        if line.lot_given:
            sh.filled(f"lines.{n}.lot", line.lot_number, "next_number",
                      f"{line.lot_number}: you did not name a lot, so the next lot number is used.")
        if line.expiry_given:
            sh.filled(f"lines.{n}.expiry", line.lot_expiry.isoformat(), "shelf_life",
                      f"{line.lot_expiry.isoformat()}: the item's shelf life of "
                      f"{line.shelf_days} days gives this date.")
    card = sh.card()
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": plan.read_set}, sort_keys=True).encode()).hexdigest()
    # goods paid now are paid out of the named account: that card asks
    return Preview(card, token, needs=ApprovalNeeds(amount=plan.total),
                   policy_class="money_out" if request.settlement == "paid_now" else None)


def goods_received_read_set(ctx: Ctx, request: GoodsReceived) -> list[tuple[str, str]]:
    return plan_goods_received(ctx, request).read_set


def _authorize(ctx: Ctx) -> None:
    from erpclaw_core.plugins import owner_of_contract
    from erpclaw_core.approvals import committing

    payables.authorize(ctx)  # live core authority plus company/core-or-stock checks
    approval_id = committing(ctx)
    contract = ctx.conn.execute(select(m.approval.c.contract).where(m.approval.c.id == approval_id,
        m.approval.c.company_id == ctx.company_id)).scalar_one_or_none() if approval_id else None
    # Another registered stock card cannot grant this operation.
    if contract != NAME or owner_of_contract(NAME) != "stock":
        raise Refusal("Goods received runs only inside its own approved stock card.", "not_approved")


def _value_shares(value: Decimal, count: int, currency: str) -> list[Decimal]:
    """The value split over that many serial units, allocated cumulatively at the currency's scale so the shares
    add to the value exactly: the last unit takes the rest."""
    if count <= 0:
        raise ValueError("a receipt splits its value over one unit at least")
    shares, done = [], Decimal(0)
    with localcontext() as precision:
        precision.prec = 60
        for step in range(1, count + 1):
            if step == count:
                shares.append(value - done)
            else:
                cumulative = quantize(value * step / count, currency)
                shares.append(cumulative - done)
                done = cumulative
    return shares


def _build_move(ctx: Ctx, pairs: dict, item_id: str, warehouse_id: str, qty: Decimal, value: Decimal,
                posting_date: date, n: int, lot_id: str | None):
    """One receipt move of an exact quantity and value, with its pair rules: a FIFO receipt joins the last open
    group of its lot where the service keeps lots on groups. One line shares its pairs, so a second move of the
    line sees the first."""
    pair = s._pair(ctx, pairs, item_id, warehouse_id, posting_date, lock=True)
    move = s.Move(pair, "in", qty, value, n, layer=pair.item["method"] == "fifo")
    if move.layer:
        if _SERVICE_EXTRAS:
            move.merge_into = s._merge_target(pair, qty, value, lot_id)
        else:
            move.merge_into = s._merge_target(pair, qty, value)
    s._apply(pair, move)
    return move


def _insert_entry(ctx: Ctx, move, posting_date: date, voucher_type: str, voucher_id: str,
                  lot_id: str | None, serial_id: str | None, unit: str | None,
                  unit_qty: Decimal | None) -> str:
    """The move's entry, FIFO rows and head update, with the lot, serial and unit the books' columns hold. A
    serial never drops off its entry silently."""
    pair = move.pair
    seq = (pair.head["last_seq"] if pair.head else 0) + 1
    eid = new_id()
    base = dict(id=eid, company_id=ctx.company_id, item_id=pair.item["item_id"], warehouse_id=pair.wh["id"],
                currency=ctx.currency, posting_date=posting_date, seq=seq, direction=move.direction,
                qty=s.qty_text(move.qty), value=quantize(move.value, ctx.currency),
                qty_after=s.qty_text(move.qty_after), value_after=quantize(move.value_after, ctx.currency),
                voucher_type=voucher_type, voucher_id=voucher_id, line_no=move.line_no,
                against_entry_id=move.against, reverses_entry_id=move.reverses, created_at=now())
    cols = _columns(ctx, "stock_ledger_entry")
    extra = {}
    if lot_id is not None and "lot_id" in cols:
        extra["lot_id"] = lot_id
    if unit is not None and "unit" in cols and "unit_qty" in cols:
        extra["unit"] = unit
        extra["unit_qty"] = s.qty_text(unit_qty)
    if serial_id is not None:
        if "serial_id" not in cols:
            raise ValueError("stock_ledger_entry has no serial_id column for this move's serial")
        extra["serial_id"] = serial_id
    if extra:
        ent = table("stock_ledger_entry", *[column(name) for name in [*base, *extra]])
        ctx.conn.execute(ent.insert().values(**base, **extra))
    else:
        ctx.conn.execute(t.entry.insert().values(**base))
    s._fifo_rows(ctx, move, eid)
    s._move_head(ctx, pair, seq, move, posting_date)
    s.note_entry_written(ctx, eid, move)
    return eid


def _write_entry(ctx: Ctx, move, posting_date: date, voucher_type: str, voucher_id: str,
                 lot_id: str | None, serial_id: str | None, unit: str | None,
                 unit_qty: Decimal | None) -> str:
    """The move's entry with its lot, serial and unit details: through the service where it stores them, else
    stored here with the columns the books hold."""
    if _SERVICE_EXTRAS:
        move.lot_id = lot_id
        move.unit = unit
        move.unit_qty = unit_qty
        move.serial_id = serial_id
        return s._entry_id(ctx, move, posting_date, voucher_type, voucher_id)
    return _insert_entry(ctx, move, posting_date, voucher_type, voucher_id, lot_id, serial_id, unit, unit_qty)


def _commit_line_moves(ctx: Ctx, line: LinePlan, posting_date: date, n: int,
                       serial_seen: set[str]) -> list[tuple]:
    """The line's moves with their lot, serial and unit details: one move, or one of quantity 1 for each serial
    number. `n` is the 1-based line number the entries carry. A new lot's number is taken here through the shared
    lot helper, the only taker of the lot series; when another card took the peeked number meanwhile the card is
    stale. A serial entry is one stock unit and carries no line unit."""
    lot_id = None
    if line.lot_number is not None:
        if line.lot_peeked is not None:
            marks = item_marks(ctx, line.item["id"])
            taken = resolve_receipt_lot(ctx, line.item["id"], line.item["name"], marks, None,
                                        line.lot_expiry, posting_date, take_number=True)
            if taken.number != line.lot_peeked:
                raise Refusal(f"Lot number {line.lot_peeked} was taken by another delivery; "
                              f"ask for a fresh card.", "stale")
            lot_id = taken.lot_id
        else:
            lot_id = _ensure_lot(ctx, line.item["id"], line.item["name"], line.lot_number,
                                 line.lot_expiry)["id"]
    pairs: dict = {}
    if not line.serials:
        move = _build_move(ctx, pairs, line.item["id"], line.warehouse["id"], line.quantity, line.value,
                           posting_date, n, lot_id)
        return [(move, lot_id, None, line.unit, line.unit_qty)]
    names = _plan_serials(ctx, line.item["id"], line.item["name"], line.source, line.quantity, n - 1,
                          serial_seen)
    out = []
    for name, share in zip(names, _value_shares(line.value, len(names), ctx.currency)):
        serial_id = _ensure_serial(ctx, line.item["id"], name)["id"]
        move = _build_move(ctx, pairs, line.item["id"], line.warehouse["id"], Decimal(1), share,
                           posting_date, n, lot_id)
        out.append((move, lot_id, serial_id, None, None))
    return out


def commit_goods_received(ctx: Ctx, request: GoodsReceived, operation_key: str) -> Result:
    _authorize(ctx)
    plan = plan_goods_received(ctx, request, lock=True)
    s.check_fresh(ctx, [], plan.read_set)
    voucher_id = new_id()
    ledger.check_post(ctx, request.posting_date, VOUCHER, voucher_id, plan.posting)
    number = next_number(ctx, "GR", request.posting_date)
    ctx.conn.execute(t.voucher.insert().values(id=voucher_id, company_id=ctx.company_id, kind="goods_received",
        number=number, posting_date=request.posting_date, reason=None, created_at=now()))
    ctx.conn.execute(t.goods_received.insert().values(id=new_id(), company_id=ctx.company_id, voucher_id=voucher_id,
        supplier_id=plan.supplier["id"], settlement=request.settlement, account_id=plan.counter["id"], number=number))
    # The next receipt of a repeated pair sees this transaction's prior entry/head,
    # preserving each owner line and the existing FIFO grouping rules.
    serial_seen: set[str] = set()
    for n, line in enumerate(plan.lines, 1):
        if line.unit is None and line.lot_number is None and not line.serials:
            move = s._receipt_move(ctx, line.item["id"], line.warehouse["id"], line.quantity, line.rate,
                                   request.posting_date, lock=True)
            move.line_no = n
            if move.qty != line.quantity or move.value != line.value:
                raise Refusal("The delivery's stock value changed; nothing was saved. Ask for a fresh card.",
                              "stale")
            eid = s._entry_id(ctx, move, request.posting_date, VOUCHER, voucher_id)
            follow(ctx, line.item["id"], line.warehouse["id"], line.bin, line.quantity, [eid])
            continue
        moves = _commit_line_moves(ctx, line, request.posting_date, n, serial_seen)
        if (sum((move.qty for move, _, _, _, _ in moves), Decimal(0)) != line.quantity
                or sum((move.value for move, _, _, _, _ in moves), Decimal(0)) != line.value):
            raise Refusal("The delivery's stock value changed; nothing was saved. Ask for a fresh card.", "stale")
        written = [_write_entry(ctx, move, request.posting_date, VOUCHER, voucher_id, lot_id, serial_id, unit,
                                unit_qty) for move, lot_id, serial_id, unit, unit_qty in moves]
        follow(ctx, line.item["id"], line.warehouse["id"], line.bin, line.quantity, written)
    if request.settlement == "still_owed":
        actual = payables.open_item(ctx, supplier_id=plan.supplier["id"], source_type=VOUCHER, source_id=voucher_id,
            source_number=number, posting_date=request.posting_date, amount=plan.total)
        expected = plan.posting[-1]
        if (actual.account_id, actual.debit, actual.credit, actual.party_id) != (
                expected.account_id, expected.debit, expected.credit, expected.party_id):
            raise Refusal("The delivery's payable changed; nothing was saved. Ask for a fresh card.", "stale")
    ledger.post(ctx, request.posting_date, VOUCHER, voucher_id, plan.posting, operation_key=operation_key)
    sh = Shown(ctx.currency)
    amount = sh.amount(plan.total, "value", number)
    return Result(f"Recorded goods received {number}, dated {request.posting_date.day} {request.posting_date:%b %Y}: "
        f"{amount} {ctx.currency}.", {"voucher_type": VOUCHER, "voucher_id": voucher_id, "number": number,
        "posting_date": request.posting_date.isoformat()}, [amount], sh.amounts)


def find_goods_received(ctx: Ctx, operation_key: str) -> Result | None:
    outcome, approval = m.operation_outcome, m.approval
    raw = ctx.conn.execute(select(outcome.c.result_json).join(approval, approval.c.id == outcome.c.approval_id).where(
        outcome.c.company_id == ctx.company_id, outcome.c.key == operation_key, outcome.c.status == "committed",
        approval.c.contract == NAME)).scalar_one_or_none()
    if raw is None:
        return None
    result = json.loads(raw)
    return Result(result["text"], result.get("data", {}), result.get("figures", []),
                  [Amount(**amount) for amount in result.get("amounts", [])])


def _quantity(value):
    return s.parse_qty(value)


Number = Annotated[Decimal, BeforeValidator(_quantity)]


class GoodsReceivedLine(ContractInput):
    item: str | None = Field(default=None, max_length=200,
        description="The item name exactly as the owner said it.")
    quantity: Number = Field(description="The quantity the owner said.")
    rate: Number = Field(description="The owner's purchase price per unit.")
    scan: str | None = Field(default=None, max_length=64,
        description="The barcode text scanned for this line.")
    unit: str | None = Field(default=None, max_length=20,
        description="The unit the quantity and price are in, e.g. box. Leave out for the item's stock unit.")
    lot: str | None = Field(default=None, max_length=60,
        description="The lot or batch number on the goods, only if the owner named one.")
    expiry: dt.date | None = Field(default=None,
        description="The lot's expiry date, if the owner said one.")
    serial: str | None = Field(default=None, max_length=60,
        description="The serial number of a single unit.")
    first_serial: str | None = Field(default=None, max_length=60,
        description="The first serial number of a range, e.g. P-101.")
    serial_count: int | None = Field(default=None, ge=1,
        description="How many serial numbers the range holds.")
    bin: str | None = Field(default=None, max_length=40,
        description="The bin the goods are put away into, only if the owner named one.")


class GoodsReceivedInput(ContractInput):
    supplier: str = Field(max_length=200,
        description="The supplier name exactly as the owner said it.")
    date: dt.date | None = Field(
        default=None, description="The receipt date if the owner said one; otherwise today.")
    lines: list[GoodsReceivedLine] = Field(min_length=1, max_length=20)
    warehouse: str | None = Field(
        default=None, max_length=140, description="The destination warehouse only if the owner named one.")
    settlement: str | None = Field(
        default=None, description="Whether the goods were paid_now or are still_owed. Leave this out unless the "
                                  "person names it; the books use paid_now when paid_from is sent, else still_owed.")
    paid_from: str | None = Field(
        default=None, max_length=200, description="The account named by the owner if paid now.")


def _request(ctx: Ctx, inp: GoodsReceivedInput) -> GoodsReceived:
    try:
        supplier = masters.find_supplier(ctx, inp.supplier)
    except Refusal as refusal:
        if refusal.code == "supplier_unknown" and not refusal.options:
            text = say("supplier_missing_for_payment", name=inp.supplier)
            tag = dimensions.not_a_master(ctx, inp.supplier, "supplier")
            raise Refusal(f"{text} {tag}" if tag else text, "supplier_unknown") from None
        raise
    warehouse = masters.match_noted(ctx, s.warehouses(ctx), inp.warehouse, "warehouse")["id"] if inp.warehouse else None
    bank_row = payables.paying_account(ctx, inp.paid_from, field="paid_from") \
        if inp.paid_from or inp.settlement == "paid_now" else None
    bank = bank_row["id"] if bank_row is not None else None
    lines = []
    for n, line in enumerate(inp.lines):
        scan = (line.scan or "").strip() or None
        said_item = (line.item or "").strip() or None
        said_unit = (line.unit or "").strip() or None
        if scan is not None:
            item, unit = _resolve_scan(ctx, scan, said_item, said_unit, n)
        else:
            if said_item is None:
                raise Refusal(f"Give the item or the barcode scan for line {n + 1}.", "item_or_scan_required",
                              field=f"lines.{n}.item")
            try:
                item = masters.find_item(ctx, said_item)
            except Refusal as error:
                error.data["field"] = f"lines.{n}.item"
                raise
            unit = said_unit
        if item["kind"] != "stock":
            raise Refusal(say("service_item_not_stock", name=item["name"]), "item_not_stock",
                          field=f"lines.{n}.item")
        item_allows(ctx, item, "buy", field=f"lines.{n}.item")
        lines.append(ReceiptLine(item["id"], line.quantity, line.rate, warehouse, scan, unit,
                                 (line.lot or "").strip() or None, line.expiry,
                                 (line.serial or "").strip() or None, (line.first_serial or "").strip() or None,
                                 line.serial_count, (line.bin or "").strip() or None))
    filled = []
    if inp.date is None:
        iso = (inp.date or ctx.today).isoformat()
        filled.append({"field": "date", "value": iso, "why": "today",
                       "text": f"{iso}: you did not send date, so today is used."})
    if inp.warehouse is None:
        filled.append({"field": "warehouse", "value": "", "why": "only_one", "text": ""})
    # A paying account named means the goods were paid; with none, the supplier is owed.
    settlement = inp.settlement
    if settlement is None and inp.paid_from:
        settlement = "paid_now"
        filled.append({"field": "settlement", "value": settlement, "why": "paid_from",
                       "text": "paid_now: you did not send settlement, and you sent paid_from, so the goods are "
                               "paid now."})
    elif settlement is None:
        settlement = "still_owed"
        filled.append({"field": "settlement", "value": settlement, "why": "no_paid_from",
                       "text": "still_owed: you did not send settlement or paid_from, so the goods are owed to "
                               "the supplier."})
    if bank_row is not None and "Read_as" in bank_row:
        filled.append({"field": "paid_from",
                       "value": f"{bank_row['number']} {bank_row['name']}",
                       "why": "read_as", "text": bank_row["Read_as"]})
    return GoodsReceived(supplier["id"], tuple(lines), inp.date or ctx.today, settlement, bank, tuple(filled))


def preview(ctx: Ctx, inp: GoodsReceivedInput) -> Preview:
    return preview_goods_received(ctx, _request(ctx, inp))


def read_set(ctx: Ctx, inp: GoodsReceivedInput) -> list[tuple[str, str]]:
    return goods_received_read_set(ctx, _request(ctx, inp))


def commit_public_goods_received(ctx: Ctx, inp: GoodsReceivedInput, key: str) -> Result:
    return commit_goods_received(ctx, _request(ctx, inp), key)


CONTRACT = WriteContract(NAME, "stock", "write",
    "Record goods received from a supplier at the owner's stated quantities and purchase prices.",
    GoodsReceivedInput, preview=preview, commit=commit_public_goods_received, read_set=read_set,
    find_by_operation_key=find_goods_received,
    moves_money=True, policy_class="routine", amounts=("value",), planned=None)

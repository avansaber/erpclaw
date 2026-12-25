"""Lots and expiry for the stock service.

A lot belongs to one item; the same number may name lots of two items. Numbers
compare trimmed and without case, in Python. Lots on hand come from the ledger
entries, in less out, grouped by the lot; stock held before tracking began is
the head less those lots. Picks take named lots first, else first expiry,
else the untracked rest. A sale refuses an expired lot unless told to use it.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import NamedTuple

from sqlalchemy import (
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    String,
    Table,
    UniqueConstraint,
    column,
    select,
    table,
)
from sqlalchemy.exc import OperationalError, ProgrammingError

from erpclaw_core import models as m
from erpclaw_core import units as core_units
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.db import APPEND
from erpclaw_core.money import fmt_qty

DECLARES = {"series": ["LOT"]}

ZERO = Decimal(0)

from sqlalchemy import MetaData as _MetaData

_lot_metadata = _MetaData()
lot = Table(
    "stock_lot",
    _lot_metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("item_id", String(36), nullable=False),
    Column("number", String(60), nullable=False),
    Column("expiry_date", Date, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(
        ["company_id", "item_id"],
        ["item.company_id", "item.id"],
        name="fk_stock_lot_item",
    ),
    UniqueConstraint("company_id", "id", name="uq_stock_lot_company_id"),
    UniqueConstraint("company_id", "item_id", "number", name="uq_stock_lot_number"),
    CheckConstraint("number <> ''", name="ck_stock_lot_number"),
)
lot.info["owner"] = "stock"
lot.info["runtime"] = APPEND


class Marks(NamedTuple):
    tracked: bool
    required_on: str
    shelf_days: int | None
    min_days: int | None


def normalize(number: str) -> str:
    return number.strip().casefold()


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


def item_marks(ctx: Ctx, item_id: str) -> Marks:
    cols = _columns(ctx, "item")
    if "lot_tracked" not in cols:
        return Marks(False, "none", None, None)
    it = table(
        "item",
        column("id"),
        column("company_id"),
        column("lot_tracked"),
        column("lot_required_on"),
        column("shelf_life_days"),
        column("min_shelf_life_days"),
    )
    try:
        row = ctx.conn.execute(
            select(
                it.c.lot_tracked,
                it.c.lot_required_on,
                it.c.shelf_life_days,
                it.c.min_shelf_life_days,
            ).where(it.c.company_id == ctx.company_id, it.c.id == item_id)
        ).mappings().first()
    except (OperationalError, ProgrammingError):
        return Marks(False, "none", None, None)
    if row is None:
        return Marks(False, "none", None, None)
    return Marks(
        bool(row["lot_tracked"]),
        row["lot_required_on"] or "none",
        row["shelf_life_days"],
        row["min_shelf_life_days"],
    )


def check_allowed(item_name: str, marks: Marks, lot_no: str | None, expiry) -> None:
    given = (lot_no or "").strip()
    if given == "" and expiry is None:
        return
    if not marks.tracked:
        shown = given if given else ""
        if shown:
            text = f"{item_name} is not tracked by lot, so it takes no lot number ({shown})."
        else:
            text = f"{item_name} is not tracked by lot, so it takes no expiry date."
        raise Refusal(text, "lot_not_tracked", item=item_name, lot=shown)


def _lots_of_item(ctx: Ctx, item_id: str) -> list[dict]:
    if not _has_table(ctx, "stock_lot"):
        return []
    try:
        rows = ctx.conn.execute(
            select(lot).where(lot.c.company_id == ctx.company_id, lot.c.item_id == item_id)
        ).mappings().all()
    except (OperationalError, ProgrammingError):
        return []
    return [dict(r) for r in rows]


def _item_name(ctx: Ctx, item_id: str) -> str:
    it = table("item", column("id"), column("company_id"), column("name"))
    try:
        name = ctx.conn.execute(
            select(it.c.name).where(it.c.company_id == ctx.company_id, it.c.id == item_id)
        ).scalar_one_or_none()
    except (OperationalError, ProgrammingError):
        return "the item"
    return name or "the item"


def find_lot_or_none(ctx: Ctx, item_id: str, number: str) -> dict | None:
    want = normalize(number)
    for r in _lots_of_item(ctx, item_id):
        if normalize(r["number"]) == want:
            return r
    return None


def find_lot(ctx: Ctx, item_id: str, number: str) -> dict:
    shown = (number or "").strip()
    rows = _lots_of_item(ctx, item_id)
    matches = [r for r in rows if normalize(r["number"]) == normalize(shown)]
    if len(matches) > 1:
        item_name = _item_name(ctx, item_id)
        raise Refusal(
            f"Lot {shown} of {item_name} matches more than one lot.",
            "lot_ambiguous",
            lot=shown,
            choices=[{"label": f"Lot {r['number']}", "ref": r["number"]} for r in matches],
        )
    if len(matches) == 1:
        return matches[0]
    item_name = _item_name(ctx, item_id)
    raise Refusal(
        f"No lot {shown} of {item_name}.",
        "lot_unknown",
        lot=shown,
        choices=[{"label": f"Lot {r['number']}", "ref": r["number"]} for r in sorted(
            rows, key=lambda r: r["number"])],
    )


def find_lot_in_books(ctx: Ctx, number: str, item_id: str | None = None) -> dict:
    shown = (number or "").strip()
    if item_id is not None:
        return find_lot(ctx, item_id, shown)
    if not _has_table(ctx, "stock_lot"):
        raise Refusal(f"There is no lot {shown}.", "lot_unknown", lot=shown)
    try:
        rows = ctx.conn.execute(
            select(lot).where(lot.c.company_id == ctx.company_id)
        ).mappings().all()
    except (OperationalError, ProgrammingError):
        raise Refusal(f"There is no lot {shown}.", "lot_unknown", lot=shown)
    matches = [dict(r) for r in rows if normalize(r["number"]) == normalize(shown)]
    if not matches:
        raise Refusal(f"There is no lot {shown}.", "lot_unknown", lot=shown)
    items = sorted({r["item_id"] for r in matches})
    if len(items) > 1:
        names = [(i, _item_name(ctx, i)) for i in items]
        raise Refusal(
            f"Lot {shown} names lots of more than one item.",
            "lot_ambiguous",
            lot=shown,
            choices=[{"label": name, "ref": i} for i, name in sorted(names, key=lambda p: p[1])],
        )
    same = [r for r in matches if r["item_id"] == items[0]]
    if len(same) > 1:
        item_name = _item_name(ctx, items[0])
        raise Refusal(
            f"Lot {shown} of {item_name} matches more than one lot.",
            "lot_ambiguous",
            lot=shown,
            choices=[{"label": f"Lot {r['number']}", "ref": r["number"]} for r in same],
        )
    return same[0]


def peek_lot_number(ctx: Ctx, posting_date: date) -> str:
    from sqlalchemy import select as sa_select

    from erpclaw_core import models as core_models

    try:
        period = ctx.conn.execute(
            sa_select(core_models.fiscal_period.c.fiscal_year_id).where(
                core_models.fiscal_period.c.company_id == ctx.company_id,
                core_models.fiscal_period.c.start_date <= posting_date,
                core_models.fiscal_period.c.end_date >= posting_date,
            )
        ).scalar_one_or_none()
        fy = None
        if period is not None:
            fy = ctx.conn.execute(
                sa_select(core_models.fiscal_year.c.label).where(
                    core_models.fiscal_year.c.id == period
                )
            ).scalar_one_or_none()
        if fy is None:
            fy = posting_date.year
        ns = core_models.number_series
        value = ctx.conn.execute(
            sa_select(ns.c.next_value).where(
                ns.c.company_id == ctx.company_id,
                ns.c.series == "LOT",
                ns.c.fiscal_year == fy,
            )
        ).scalar_one_or_none()
        return f"LOT-{fy}-{(value or 1):05d}"
    except (OperationalError, ProgrammingError):
        return f"LOT-{posting_date.year}-00001"


def _entry_lot_cols(ctx: Ctx) -> bool:
    return "lot_id" in _columns(ctx, "stock_ledger_entry")


def _layer_lot_cols(ctx: Ctx) -> bool:
    return "lot_id" in _columns(ctx, "stock_layer")


def _entry_unit_cols(ctx: Ctx) -> bool:
    cols = _columns(ctx, "stock_ledger_entry")
    return "unit" in cols and "unit_qty" in cols


def _shelf_expiry(posting: date, days: int | None) -> date | None:
    if days is None:
        return None
    from datetime import timedelta

    return posting + timedelta(days=days)


def _format_day(value: date) -> str:
    return f"{value.day} {value:%b %Y}"


class ReceiptLot(NamedTuple):
    lot_id: str | None
    number: str | None
    expiry: date | None
    warning: str | None
    filled_number: str | None
    filled_expiry: str | None


def resolve_receipt_lot(
    ctx: Ctx,
    item_id: str,
    item_name: str,
    marks: Marks,
    lot_no: str | None,
    expiry,
    posting_date: date,
    *,
    take_number: bool,
) -> ReceiptLot:
    given = (lot_no or "").strip()
    exp = expiry
    if isinstance(exp, str):
        try:
            exp = date.fromisoformat(exp)
        except ValueError:
            exp = None
    if isinstance(exp, datetime):
        exp = exp.date()
    check_allowed(item_name, marks, given or None, exp)
    if not marks.tracked:
        return ReceiptLot(None, None, None, None, None, None)
    if given:
        found = find_lot_or_none(ctx, item_id, given)
        if found is not None:
            if exp is not None and found["expiry_date"] is not None and exp != found["expiry_date"]:
                raise Refusal(
                    f"Lot {found['number']} of {item_name} expires on "
                    f"{_format_day(found['expiry_date'])}, not {_format_day(exp)}.",
                    "lot_expiry_differs",
                    lot=found["number"],
                )
            keep = found["expiry_date"] if found["expiry_date"] is not None else exp
            warn = _shelf_warning(item_name, found["number"], keep, posting_date, marks.min_days)
            return ReceiptLot(found["id"], found["number"], keep, warn, None, None)
        use_exp = exp if exp is not None else _shelf_expiry(posting_date, marks.shelf_days)
        warn = _shelf_warning(item_name, given, use_exp, posting_date, marks.min_days)
        filled = use_exp.isoformat() if exp is None and use_exp is not None else None
        if not take_number:
            return ReceiptLot(None, given, use_exp, warn, None, filled)
        lid = _insert_lot(ctx, item_id, given, use_exp)
        return ReceiptLot(lid, given, use_exp, warn, None, filled)
    if marks.required_on in ("receipt", "both"):
        raise Refusal(
            f"{item_name} needs a lot number on each receipt.",
            "lot_required",
            item=item_name,
        )
    use_exp = exp if exp is not None else _shelf_expiry(posting_date, marks.shelf_days)
    if take_number:
        from erpclaw_core.numbering import next_number

        number = next_number(ctx, "LOT", posting_date)
    else:
        number = peek_lot_number(ctx, posting_date)
        return ReceiptLot(
            None, number, use_exp,
            _shelf_warning(item_name, number, use_exp, posting_date, marks.min_days),
            number, use_exp.isoformat() if use_exp is not None else None,
        )
    lid = _insert_lot(ctx, item_id, number, use_exp)
    warn = _shelf_warning(item_name, number, use_exp, posting_date, marks.min_days)
    filled_exp = use_exp.isoformat() if exp is None and use_exp is not None else None
    return ReceiptLot(lid, number, use_exp, warn, number, filled_exp)


def _insert_lot(ctx: Ctx, item_id: str, number: str, expiry: date | None) -> str:
    lid = new_id()
    try:
        ctx.conn.execute(
            lot.insert().values(
                id=lid, company_id=ctx.company_id, item_id=item_id,
                number=number.strip(), expiry_date=expiry, created_at=now(),
            )
        )
    except (OperationalError, ProgrammingError):
        from sqlalchemy.schema import CreateTable

        try:
            ctx.conn.execute(CreateTable(lot, if_not_exists=True))
        except Exception:
            pass
        ctx.conn.execute(
            lot.insert().values(
                id=lid, company_id=ctx.company_id, item_id=item_id,
                number=number.strip(), expiry_date=expiry, created_at=now(),
            )
        )
    return lid


def _shelf_warning(item: str, number: str, expiry: date | None, posting: date, least: int | None) -> str | None:
    if expiry is None or least is None:
        return None
    left = (expiry - posting).days
    if left >= (least or 0):
        return None
    return (
        f"Lot {number} of {item} expires on {_format_day(expiry)}, "
        f"{left} days after receipt, below the least {least} days."
    )


class LotHand(NamedTuple):
    lot_id: str
    number: str
    expiry: date | None
    qty: Decimal
    value: Decimal | None  # None when the caller passed `valued=False`
    first_seq: int


def lot_values(ctx: Ctx, item_id: str, warehouse_id: str, held: list[tuple[str, Decimal]]) -> dict[str, Decimal]:
    """The value of each lot a place holds: its part of the value of the place, so that the lots and the goods with
    no lot always add up to the stock value. `held` is each lot with its quantity, in the one order that both
    methods keep (first entry first).

    FIFO: the sum of the open cost groups of the lot. Average cost: the value of the place by quantity, with running
    totals, so that a cent never goes astray and the last part takes the rest (the last lot when the lots hold all
    the goods, else the goods with no lot). Read from the entries as they stand: nothing is stored."""
    from . import service as s
    from .valuation import _rounded

    if not held:
        return {}
    if s.stock_item(ctx, item_id)["method"] == "fifo":
        lot_of = s._group_lot_map(ctx, item_id, warehouse_id)
        out = {lid: ZERO for lid, _ in held}
        for group in s.fifo_groups(ctx, item_id, warehouse_id):
            lid = lot_of.get(group.id)
            if lid in out and group.qty > 0:
                out[lid] += group.value
        return out
    place = s.head(ctx, item_id, warehouse_id)
    if place is None or place["qty"] <= 0:
        return {lid: ZERO for lid, _ in held}
    out = {}
    run_qty, given = ZERO, ZERO
    for lid, qty in held:
        run_qty += qty
        upto = place["value"] if run_qty >= place["qty"] else _rounded(
            place["value"], run_qty, place["qty"], ctx.currency)
        out[lid] = upto - given
        given = upto
    return out


def lots_on_hand(ctx: Ctx, item_id: str, warehouse_id: str, *, valued: bool = True) -> list[LotHand]:
    """Each lot the pair holds above zero, with its quantity and its value. Only the stock list with a lot and the
    count plan read the value; every other caller passes `valued=False` and reads the quantity alone."""
    if not _has_table(ctx, "stock_lot") or not _entry_lot_cols(ctx):
        return []
    ent = table(
        "stock_ledger_entry",
        column("company_id"), column("item_id"), column("warehouse_id"),
        column("direction"), column("qty"), column("lot_id"),
        column("seq"), column("posting_date"),
    )
    try:
        rows = ctx.conn.execute(
            select(
                ent.c.lot_id, ent.c.direction, ent.c.qty, ent.c.seq,
            ).where(
                ent.c.company_id == ctx.company_id,
                ent.c.item_id == item_id,
                ent.c.warehouse_id == warehouse_id,
                ent.c.lot_id.is_not(None),
            ).order_by(ent.c.seq)
        ).mappings().all()
    except (OperationalError, ProgrammingError):
        return []
    by_lot: dict[str, dict] = {}
    for r in rows:
        key = r["lot_id"]
        slot = by_lot.setdefault(key, {"qty": ZERO, "seq": r["seq"]})
        sign = 1 if r["direction"] == "in" else -1
        rq = r["qty"] if isinstance(r["qty"], Decimal) else Decimal(str(r["qty"]))
        slot["qty"] += sign * rq
    out: list[LotHand] = []
    for lid, slot in by_lot.items():
        if slot["qty"] <= 0:
            continue
        try:
            lrow = ctx.conn.execute(
                select(lot.c.number, lot.c.expiry_date).where(
                    lot.c.company_id == ctx.company_id, lot.c.id == lid
                )
            ).mappings().first()
        except (OperationalError, ProgrammingError):
            continue
        if lrow is None:
            continue
        out.append(LotHand(lid, lrow["number"], lrow["expiry_date"], slot["qty"], None, slot["seq"]))
    if valued and out:
        values = lot_values(ctx, item_id, warehouse_id, [(h.lot_id, h.qty) for h in out])
        out = [h._replace(value=values[h.lot_id]) for h in out]
    return out


def lot_number(ctx: Ctx, lot_id: str) -> str:
    """The number of a lot by its id (the id itself when the lot row is gone)."""
    found = ctx.conn.execute(select(lot.c.number).where(
        lot.c.company_id == ctx.company_id, lot.c.id == lot_id)).scalar_one_or_none()
    return found if found is not None else lot_id


def expired(number: str, expiry: date | None, posting: date) -> bool:
    return expiry is not None and expiry < posting


def order_for_pick(hands: list[LotHand]) -> list[LotHand]:
    dated = sorted([h for h in hands if h.expiry is not None], key=lambda h: (h.expiry, h.first_seq))
    undated = sorted([h for h in hands if h.expiry is None], key=lambda h: h.first_seq)
    return dated + undated


class Pick(NamedTuple):
    lot_id: str | None
    number: str | None
    expiry: date | None
    qty: Decimal


def pick_lots(
    ctx: Ctx,
    item_id: str,
    item_name: str,
    warehouse_id: str,
    warehouse_name: str,
    qty: Decimal,
    lot_no: str | None,
    posting_date: date,
    use_expired: bool,
    is_sale: bool,
    marks: Marks,
    head_qty: Decimal,
) -> list[Pick]:
    given = (lot_no or "").strip()
    if not marks.tracked:
        check_allowed(item_name, marks, given or None, None)
        return [Pick(None, None, None, qty)]
    hands = lots_on_hand(ctx, item_id, warehouse_id, valued=False)
    by_norm = {normalize(h.number): h for h in hands}
    if given:
        hand = by_norm.get(normalize(given))
        have = hand.qty if hand is not None else ZERO
        if hand is None or have < qty:
            held = have
            raise Refusal(
                f"Lot {given} of {item_name} holds {fmt_qty(held)} in {warehouse_name}, "
                f"less than {fmt_qty(qty)}.",
                "lot_short",
                lot=given, on_hand=fmt_qty(held),
            )
        if is_sale and not use_expired and expired(hand.number, hand.expiry, posting_date):
            raise Refusal(
                f"Lot {hand.number} of {item_name} expired on {_format_day(hand.expiry)}. "
                "Write it off, or say to sell from the expired lot.",
                "expired_lot",
                lot=hand.number,
            )
        return [Pick(hand.lot_id, hand.number, hand.expiry, qty)]
    if is_sale and marks.required_on in ("issue", "both"):
        choices = [
            {"label": f"Lot {h.number} ({fmt_qty(h.qty)} on hand)", "ref": h.number}
            for h in order_for_pick(hands)
        ]
        raise Refusal(
            f"{item_name} needs a lot number on each sale.",
            "lot_required",
            item=item_name,
            choices=choices,
        )
    ordered = order_for_pick(hands)
    if is_sale and not use_expired:
        for h in ordered:
            if h.qty > 0 and expired(h.number, h.expiry, posting_date):
                raise Refusal(
                    f"Lot {h.number} of {item_name} expired on {_format_day(h.expiry)}. "
                    "Write it off, or say to sell from the expired lot.",
                    "expired_lot",
                    lot=h.number,
                )
            break
    takes: list[Pick] = []
    left = qty
    for h in ordered:
        if left <= 0:
            break
        if h.qty <= 0:
            continue
        take = h.qty if h.qty < left else left
        takes.append(Pick(h.lot_id, h.number, h.expiry, take))
        left -= take
    if left > 0:
        takes.append(Pick(None, None, None, left))
    return takes


def lot_row(number: str, qty_text: str, unit_word: str, expiry=None) -> dict:
    exp = expiry
    if isinstance(exp, datetime):
        exp = exp.date()
    if isinstance(exp, str):
        try:
            exp = date.fromisoformat(exp)
        except ValueError:
            return {
                "label": f"Lot {number}",
                "value": f"{qty_text} {unit_word} from lot {number}, expiring {expiry}",
                "figures": [{"text": qty_text, "kind": "quantity"}],
            }
    when = f", expiring {_format_day(exp)}" if exp is not None else ", no expiry date"
    return {
        "label": f"Lot {number}",
        "value": f"{qty_text} {unit_word} from lot {number}{when}",
        "figures": [{"text": qty_text, "kind": "quantity"}],
    }


def return_lot_row(number: str, qty_text: str, unit_word: str, expiry=None) -> dict:
    """The card line of goods that come back into one lot: "Lot LH-2609, expires 31 Mar 2027: 120 each". A lot with
    no expiry date names none."""
    exp = expiry
    if isinstance(exp, datetime):
        exp = exp.date()
    if isinstance(exp, str):
        try:
            exp = date.fromisoformat(exp)
        except ValueError:
            exp = None
    when = f", expires {_format_day(exp)}" if exp is not None else ""
    return {
        "label": f"Lot {number}{when}",
        "value": f"{qty_text} {unit_word}",
        "figures": [{"text": qty_text, "kind": "quantity"}],
    }


def lot_card_rows(picks: list[Pick], unit_word: str) -> list[dict]:
    rows: list[dict] = []
    for p in picks:
        if p.lot_id is None:
            rows.append({
                "label": "No lot",
                "value": f"{fmt_qty(p.qty)} {unit_word} with no lot",
                "figures": [{"text": fmt_qty(p.qty), "kind": "quantity"}],
            })
            continue
        rows.append(lot_row(p.number or "", fmt_qty(p.qty), unit_word, p.expiry))
    return rows


def unit_card_row(qty_text: str, unit_name: str, stock_text: str, stock_unit: str) -> dict:
    return {
        "label": "Unit",
        "value": f"{qty_text} {unit_name} = {stock_text} {stock_unit}",
    }


class Converted(NamedTuple):
    stock_quantity: Decimal
    stock_unit: str
    factor: Decimal


def convert_quantity(ctx: Ctx, item: dict, qty_text: str, unit_name: str | None) -> Converted | None:
    if unit_name is None or (unit_name or "").strip() == "":
        return None
    out = core_units.stock_quantity(ctx, item, Decimal(qty_text), unit_name)
    return Converted(out.stock_quantity, out.stock_unit, out.factor)

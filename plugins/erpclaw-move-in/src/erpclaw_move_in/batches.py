"""Move-in batches: the dedup, the sign-off read and the batch record.

A batch is one imported file: its number, kind, file, map, counts, totals
and one row per data row. The file's sha256 refuses in the whole books,
across kinds: the same bytes never import twice.

Every import commits under the chain lock, which serializes the imports and
the hand cards; the batch number is the highest plus one under it. The
record takes the lock itself, so it stays true however a kind calls it.
"""
from __future__ import annotations

import json
import re
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select

from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.ledger import lock_chain

from .column_map import TypedRow
from .held import HeldFile

_PLAIN = re.compile(r"^-?[0-9]+(\.[0-9]+)?$")
_TOTALS = ("total", "debit", "credit", "plug", "object_count", "income_to_equity",
           "voucher_number", "mode", "operation_key", "batch_date")
_ROW_KEYS = ("row_no", "old_ref", "local_kind", "local_id", "label", "account_id",
             "debit", "credit", "row_role")


def _tables():
    """The move-in tables module."""
    from . import tables as movein_tables

    return movein_tables


def _held_name(held: HeldFile | dict) -> str:
    return held.name if isinstance(held, HeldFile) else held["name"]


def _held_sha(held: HeldFile | dict) -> str:
    return held.sha256 if isinstance(held, HeldFile) else held["sha256"]


def _as_row_dicts(rows: Sequence[TypedRow] | Sequence[dict]) -> list[dict]:
    """Each batch row as a plain map: a typed row carries its stored keys in
    its values, with its file line when the values name none."""
    out = []
    for row in rows:
        if isinstance(row, TypedRow):
            entry = {"row_no": row.number, **{k: v for k, v in row.values.items()}}
            out.append(entry)
        else:
            out.append(row)
    return out


def check_new_file(ctx: Ctx, held: HeldFile | dict) -> None:
    """Refuse when the held bytes already imported in these books, in any
    kind: the file names the first batch."""
    tables = _tables()
    number = ctx.conn.execute(select(tables.batch.c.number).where(
        tables.batch.c.company_id == ctx.company_id,
        tables.batch.c.file_sha256 == _held_sha(held),
        tables.batch.c.state == "committed")).scalar()
    if number is not None:
        raise Refusal(f"{_held_name(held)} was already imported as batch {number}.",
                      "file_already_imported", field="file")


def signed_off(ctx: Ctx) -> dict | None:
    """The books' sign-off row, or nothing when the move is not signed off."""
    tables = _tables()
    row = ctx.conn.execute(select(tables.signoff).where(
        tables.signoff.c.company_id == ctx.company_id)).mappings().first()
    return dict(row) if row is not None else None


def refuse_if_signed_off(ctx: Ctx) -> None:
    """Refuse when the move is signed off: an import that posts after the
    sign-off enters by hand instead. The masters and the chart never call
    this: they mix freely with the move at any time."""
    signoff = signed_off(ctx)
    if signoff is not None:
        day = signoff["signed_on"]
        raise Refusal(f"This move was signed off on {day.day} {day:%b %Y}; "
                      "enter a later open item by hand.", "movein_signed_off")


def find_batch(ctx: Ctx, kind: str | None = None) -> dict | None:
    """The oldest committed batch of one kind, or of any kind when none is
    named; nothing when the books hold none."""
    tables = _tables()
    query = (select(tables.batch)
             .where(tables.batch.c.company_id == ctx.company_id,
                    tables.batch.c.state == "committed")
             .order_by(tables.batch.c.number))
    if kind is not None:
        query = query.where(tables.batch.c.kind == kind)
    row = ctx.conn.execute(query).mappings().first()
    return dict(row) if row is not None else None


def _stored(value: Decimal | int | str | None) -> str | None:
    """A total as the batch keeps it: plain decimal text, or nothing."""
    if value is None:
        return None
    text = f"{value:f}" if isinstance(value, Decimal) else str(value)
    if _PLAIN.match(text) is None:
        raise ValueError(f"a batch total is plain decimal text, not {text!r:.40}")
    return text


def record(ctx: Ctx, kind: str, held: HeldFile | dict, source: str,
           column_map: dict[str, str] | None,
           rows: Sequence[TypedRow] | list[dict[str, Any]], **totals: Any) -> int:
    """Write the batch row with the next number of the company and its rows;
    returns the number.

    Each row names its file line (`row_no`) and, as the kind keeps them, the
    old reference, the local kind, id and label, the account and the debit,
    credit and role. Totals name `total`, `debit`, `credit`, `plug`,
    `object_count`, `income_to_equity`, `voucher_number`, `mode`,
    `operation_key` and `batch_date` (the card's day when left out).
    """
    unknown = sorted(set(totals) - set(_TOTALS))
    if unknown:
        raise ValueError(f"a batch keeps no total {unknown[0]!r}")
    entries = _as_row_dicts(rows)
    for entry in entries:
        extra = sorted(set(entry) - set(_ROW_KEYS))
        if extra:
            raise ValueError(f"a batch row keeps no {extra[0]!r}")
        if not isinstance(entry.get("row_no"), int) or entry["row_no"] < 2:
            raise ValueError("a batch row names its file line, 2 or more")
    lock_chain(ctx)
    tables = _tables()
    top = ctx.conn.execute(select(func.max(tables.batch.c.number)).where(
        tables.batch.c.company_id == ctx.company_id)).scalar()
    number = (top or 0) + 1
    batch_date = totals.get("batch_date", ctx.today)
    if isinstance(batch_date, str):
        batch_date = date.fromisoformat(batch_date)
    batch_id = new_id()
    ctx.conn.execute(tables.batch.insert().values(
        id=batch_id, company_id=ctx.company_id, number=number, kind=kind,
        file_name=_held_name(held), file_sha256=_held_sha(held), source=source,
        column_map=None if column_map is None else json.dumps(column_map),
        mode=totals.get("mode"), row_count=len(entries),
        object_count=totals.get("object_count", len(entries)),
        total=_stored(totals.get("total")), debit=_stored(totals.get("debit")),
        credit=_stored(totals.get("credit")), plug=_stored(totals.get("plug")),
        income_to_equity=bool(totals.get("income_to_equity", False)),
        voucher_number=totals.get("voucher_number"), state="committed",
        batch_date=batch_date, created_by=ctx.actor, created_at=now(),
        operation_key=totals.get("operation_key")))
    for entry in entries:
        ctx.conn.execute(tables.batch_row.insert().values(
            id=new_id(), company_id=ctx.company_id, batch_id=batch_id,
            row_no=entry["row_no"], old_ref=entry.get("old_ref"),
            local_kind=entry.get("local_kind"), local_id=entry.get("local_id"),
            label=entry.get("label"), account_id=entry.get("account_id"),
            debit=_stored(entry.get("debit")), credit=_stored(entry.get("credit")),
            row_role=entry.get("row_role")))
    return number

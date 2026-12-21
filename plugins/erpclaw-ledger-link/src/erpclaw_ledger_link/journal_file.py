"""The journal file: eligible postings, their CSV rows, and the ZIP that carries them.

One row per ledger line, in posting order, with the mapped account name, the posting memo, the stored books
amounts and the party name on receivable and payable lines. The ZIP bytes repeat exactly, so writing a batch
again can be compared with what was written first.
"""
from __future__ import annotations

import csv
import hashlib
import io
import os
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from itertools import takewhile
from pathlib import Path

from sqlalchemy import select

from erpclaw_core import journal_export
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, new_id
from erpclaw_core.db import data_root
from erpclaw_core.document_numbers import numbers_for
from erpclaw_core.integration import account_codes
from erpclaw_core.ledger import CLOSING, OPENING
from erpclaw_core.money import to_decimal

from . import tables as t

SYSTEM = "QuickBooks Online"
HEADER = ("Journal No.", "Journal Date", "Account Name", "Journal/Description", "Debits", "Credits", "Name")
ZERO = Decimal(0)
LOOKUP_SIZE = 5000  # postings per number lookup, well inside what one query may carry


@dataclass
class Selection:
    postings: list[dict] = field(default_factory=list)  # posting rows in posting order
    omitted: dict[str, int] = field(default_factory=dict)  # kind -> count left out
    debit_total: Decimal = ZERO
    credit_total: Decimal = ZERO
    line_count: int = 0


def _batched_ids(ctx: Ctx) -> set[str]:
    return set(ctx.conn.execute(select(t.batch_posting.c.posting_id).where(
        t.batch_posting.c.company_id == ctx.company_id)).scalars())


def _unbatched(ctx: Ctx, up_to: date) -> list[dict]:
    batched = _batched_ids(ctx)
    rows = [dict(r) for r in ctx.conn.execute(select(m.posting).where(
        m.posting.c.company_id == ctx.company_id,
        m.posting.c.posting_date <= up_to).order_by(m.posting.c.seq)).mappings()]
    return [r for r in rows if r["id"] not in batched]


def select_postings(ctx: Ctx, up_to: date, include_opening: bool) -> Selection:
    """Every unbatched posting on or before the day, less the kinds left out. Reversals stand as their own
    postings. The year-end close is always left out; openings only when asked for."""
    rows = _unbatched(ctx, up_to)
    omitted: dict[str, int] = {}
    closing = sum(1 for r in rows if r["voucher_type"] == CLOSING)
    if closing:
        omitted[CLOSING] = closing
    opening = sum(1 for r in rows if r["voucher_type"] == OPENING)
    if opening and not include_opening:
        omitted[OPENING] = opening
    postings = [r for r in rows if r["voucher_type"] != CLOSING
                and (include_opening or r["voucher_type"] != OPENING)]
    return Selection(postings=postings, omitted=omitted)


def _numbers_before(ctx: Ctx, batch_number: str) -> set[str]:
    """The document numbers of the postings in the batches made before this one: in every batch, when this
    one is not made yet."""
    made = ctx.conn.execute(select(t.batch.c.id, t.batch.c.number).where(
        t.batch.c.company_id == ctx.company_id).order_by(t.batch.c.created_at, t.batch.c.number)).all()
    earlier = [row.id for row in takewhile(lambda row: row.number != batch_number, made)]
    pairs = [tuple(row) for row in ctx.conn.execute(
        select(m.posting.c.voucher_type, m.posting.c.voucher_id)
        .join(t.batch_posting, t.batch_posting.c.posting_id == m.posting.c.id)
        .where(t.batch_posting.c.company_id == ctx.company_id, t.batch_posting.c.batch_id.in_(earlier))
        .distinct()).all()]
    out: set[str] = set()
    for start in range(0, len(pairs), LOOKUP_SIZE):
        out.update(numbers_for(ctx, "ledger_link", set(pairs[start:start + LOOKUP_SIZE])).values())
    return out


def journal_numbers(ctx: Ctx, postings: list[dict], batch_number: str, shared: bool = False,
                    earlier: bool = True) -> list[str]:
    """Each posting's Journal No., in posting order: its document number, or the batch number and position
    when it has none or an earlier posting already took it, in this batch or one made before it. Batches
    already written may be numbered otherwise: without `earlier` only this batch's postings count, and
    `shared` lets postings repeat a document number."""
    numbers = numbers_for(ctx, "ledger_link",
                          {(p["voucher_type"], p["voucher_id"]) for p in postings})
    out: list[str] = []
    used = _numbers_before(ctx, batch_number) if earlier and not shared else set()
    for position, posting in enumerate(postings, 1):
        number = numbers.get((posting["voucher_type"], posting["voucher_id"]))
        if number is None or (not shared and number in used):
            number = f"{batch_number}-{position}"
        used.add(number)
        out.append(number)
    return out


def saved_numbers(ctx: Ctx, batch: dict, postings: list[dict]) -> list[str] | None:
    """Each posting's Journal No. as the batch's file on disk holds it, or None when that file cannot be
    read or is not the one written."""
    try:
        payload = (data_root() / "exports" / batch["file_name"]).read_bytes()
    except OSError:
        return None
    if digest_of(payload) != batch["digest"]:
        return None
    with zipfile.ZipFile(io.BytesIO(payload)) as bundle:
        text = bundle.read(bundle.namelist()[0]).decode()
    rows = list(csv.reader(io.StringIO(text, newline="")))[1:]
    lo = min(p["posting_date"] for p in postings)
    hi = max(p["posting_date"] for p in postings)
    lines = Counter(row["seq"] for row in ctx.conn.execute(
        journal_export.journal_query(ctx.company_id, lo, hi)).mappings())
    out: list[str] = []
    first = 0  # the file holds each posting's lines together, in posting order
    for posting in postings:
        out.append(rows[first][0])
        first += lines[posting["seq"]]
    return out


def journal_rows(ctx: Ctx, postings: list[dict], batch_number: str,
                 numbers: list[str] | None = None) -> tuple[list[list], Decimal, Decimal]:
    """The file's rows over the selected postings: one journal entry per posting, one row per ledger line,
    balanced on the stored books amounts. Every account in the file must be mapped. `numbers` gives the
    Journal Nos. of a file written before."""
    if not postings:
        return [], ZERO, ZERO
    lo = min(r["posting_date"] for r in postings)
    hi = max(r["posting_date"] for r in postings)
    queried = ctx.conn.execute(journal_export.journal_query(ctx.company_id, lo, hi)).mappings().all()
    by_seq: dict[int, list[dict]] = {}
    for row in queried:
        by_seq.setdefault(row["seq"], []).append(dict(row))
    accounts = {r["number"]: dict(r) for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id)).mappings()}
    codes = account_codes(ctx, SYSTEM, sorted({accounts[r["account_number"]]["id"]
                                                for rows in by_seq.values() for r in rows
                                                if r["seq"] in {p["seq"] for p in postings}}))
    out: list[list] = []
    debit_total = ZERO
    credit_total = ZERO
    if numbers is None:
        numbers = journal_numbers(ctx, postings, batch_number)
    for posting, journal_no in zip(postings, numbers):
        for row in by_seq.get(posting["seq"], []):
            account = accounts[row["account_number"]]
            debit = to_decimal(row["functional_debit"])
            credit = to_decimal(row["functional_credit"])
            debit_total += debit
            credit_total += credit
            name = row["party"] or "" if account["account_type"] in ("receivable", "payable") else ""
            out.append([journal_no, row["posting_date"], codes[account["id"]], row["memo"] or "",
                        format(debit, "f") if debit else "", format(credit, "f") if credit else "", name])
    return out, debit_total, credit_total


def csv_bytes(rows: list[list]) -> bytes:
    """The CSV text: the header row, then one row per ledger line, each cell through the journal cell writer."""
    record = io.StringIO(newline="")
    writer = csv.writer(record, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    out = io.StringIO(newline="")

    def write_row(values) -> None:
        record.seek(0)
        record.truncate()
        writer.writerow(values)
        out.write(record.getvalue()[:-2] + "\n")

    write_row(HEADER)
    for row in rows:
        write_row([journal_export.cell(column, value) for column, value in zip(HEADER, row)])
    return out.getvalue().encode()


def zip_bytes(csv_data: bytes, inner_name: str) -> bytes:
    """One ZIP holding the CSV, repeatable byte for byte: a fixed stamp, name and compression."""
    buffer = io.BytesIO()
    info = zipfile.ZipInfo(inner_name, date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o600 << 16
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as bundle:
        bundle.writestr(info, csv_data)
    return buffer.getvalue()


def digest_of(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _publish_bytes(path: Path, payload: bytes) -> None:
    """The bytes at `path`, mode 0600, never overwriting: a temp file plus a link, as the export does."""
    if os.path.lexists(path):
        raise FileExistsError(str(path))
    temp = path.with_name(f".{path.name}.{new_id()}.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(payload)
            out.flush()
            os.fsync(out.fileno())
        os.link(temp, path)
    except FileExistsError:
        raise
    finally:
        temp.unlink(missing_ok=True)


def free_name(stem: str) -> str:
    """The name `publish_zip` would give now: `{stem}.zip`, numbered while the name is taken."""
    directory = data_root() / "exports"
    n = 1
    name = f"{stem}.zip"
    while os.path.lexists(directory / name):
        n += 1
        name = f"{stem}-{n}.zip"
    return name


def publish_zip(stem: str, payload: bytes) -> str:
    """The payload under `{data root}/exports/` as `{stem}.zip`, numbered while the name is taken."""
    directory = data_root() / "exports"
    directory.mkdir(parents=True, exist_ok=True)
    n = 1
    while True:
        name = f"{stem}.zip" if n == 1 else f"{stem}-{n}.zip"
        try:
            _publish_bytes(directory / name, payload)
            return name
        except FileExistsError:
            n += 1


def totals_for(ctx: Ctx, postings: list[dict]) -> tuple[int, Decimal, Decimal]:
    """Line count and books totals over the selected postings, from the stored amounts."""
    if not postings:
        return 0, ZERO, ZERO
    lo = min(r["posting_date"] for r in postings)
    hi = max(r["posting_date"] for r in postings)
    seqs = {p["seq"] for p in postings}
    lines = 0
    debit = ZERO
    credit = ZERO
    for row in ctx.conn.execute(journal_export.journal_query(ctx.company_id, lo, hi)).mappings():
        if row["seq"] in seqs:
            lines += 1
            debit += to_decimal(row["functional_debit"])
            credit += to_decimal(row["functional_credit"])
    return lines, debit, credit

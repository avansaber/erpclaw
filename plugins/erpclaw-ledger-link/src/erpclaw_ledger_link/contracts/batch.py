"""Ledger batch cards and reads: make a journal file of the postings not yet in one, confirm its import,
and write the same file again when the first import failed."""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import ledger, models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.ledger import CLOSING, OPENING
from erpclaw_core.numbering import next_number
from erpclaw_core.outcomes import committed_result

from .. import journal_file
from .. import tables as t

ZERO = Decimal(0)
AGAIN_WARNING = ("Importing this file into QuickBooks Online when the first import worked counts every line "
                 "twice. Use it only when the first import failed.")


@dataclass
class Plan:
    postings: list[dict]
    omitted: dict[str, int]
    up_to: date
    include_opening: bool
    line_count: int = 0
    debit_total: Decimal = ZERO
    credit_total: Decimal = ZERO
    file_name: str = ""
    number: str = ""


def _generated(ctx: Ctx) -> dict | None:
    row = ctx.conn.execute(select(t.batch).where(
        t.batch.c.company_id == ctx.company_id, t.batch.c.status == "generated")
        .order_by(t.batch.c.created_at, t.batch.c.number)).mappings().first()
    return dict(row) if row is not None else None


def _refusal_for_today(ctx: Ctx, refused: Refusal) -> Refusal:
    """Why no batch can be made today, and what to do: the books' own refusal names only a day, which the
    owner did not give."""
    why = "A batch is numbered by the day it is made, whatever dates its file covers, so today needs an open period."
    today = ctx.today.isoformat()
    if refused.code == "no_period":
        opens = refused.data.get("next_action") == "open_fiscal_year"
        todo = "Open the next fiscal year, then make the batch again." if opens else \
            "Make the batch on a day that has an open accounting period."
        return Refusal(f"There is no accounting period for today, {today}. {why} {todo}", refused.code,
                       **refused.data)
    period = ledger.find_period(ctx, ctx.today)
    later = ctx.conn.execute(select(m.fiscal_period.c.start_date).where(
        m.fiscal_period.c.company_id == ctx.company_id, m.fiscal_period.c.status == "open",
        m.fiscal_period.c.start_date > ctx.today).order_by(m.fiscal_period.c.start_date).limit(1)).scalar()
    data = dict(refused.data)
    if later is None:
        data["next_action"] = "open_fiscal_year"
        after = period["end_date"] + timedelta(days=1)
        todo = f"Open the next fiscal year, then make the batch on or after {after.isoformat()}."
    else:
        todo = f"Make the batch on or after {later.isoformat()}."
    return Refusal(f"The period {period['start_date'].isoformat()} to {period['end_date'].isoformat()}, which "
                   f"holds today, {today}, is {period['status']}. {why} {todo}", refused.code, **data)


def _peek_number(ctx: Ctx) -> str:
    """The next LB number for today's fiscal year, read without taking it: a preview writes nothing,
    so the number is taken only at commit, in the same shape `next_number` gives it."""
    try:
        period = ledger.open_period(ctx, ctx.today)
    except Refusal as refused:
        raise _refusal_for_today(ctx, refused) from None
    fy = ctx.conn.execute(select(m.fiscal_year.c.label).where(
        m.fiscal_year.c.id == period["fiscal_year_id"])).scalar_one()
    value = ctx.conn.execute(select(m.number_series.c.next_value).where(
        m.number_series.c.company_id == ctx.company_id, m.number_series.c.series == "LB",
        m.number_series.c.fiscal_year == fy)).scalar_one_or_none() or 1
    return f"LB-{fy}-{value:05d}"


def _omitted_words(kind: str) -> str:
    return "year-end closing postings" if kind == CLOSING else "opening postings"


def _nothing_words(up_to: date, omitted: dict[str, int]) -> str:
    if not omitted:
        return f"Every posting up to {up_to.isoformat()} is already in a batch."
    left = " and ".join(f"{count} {_omitted_words(kind)}" for kind, count in sorted(omitted.items()))
    hint = " Set include_opening to take the opening postings." if OPENING in omitted else ""
    return f"No posting up to {up_to.isoformat()} is left to take. Left out: {left}.{hint}"


def _plan(ctx: Ctx, up_to: date, include_opening: bool, check_unconfirmed: bool = True) -> Plan:
    if check_unconfirmed:
        pending = _generated(ctx)
        if pending is not None:
            raise Refusal(f"Batch {pending['number']} is not confirmed yet. Confirm its import with "
                          f"confirm_ledger_batch first.", "ll_batch_unconfirmed")
    selection = journal_file.select_postings(ctx, up_to, include_opening)
    if not selection.postings:
        raise Refusal(_nothing_words(up_to, selection.omitted), "ll_nothing_to_export")
    lines, debit, credit = journal_file.totals_for(ctx, selection.postings)
    # Every account in the file must be mapped before anything is written: the rows build refuses
    # naming each missing account. The card names the file the peeked number will give; the real
    # number is taken at commit alone.
    # A batch posts nothing, so it is numbered by the day it is made: the day asked for may be locked.
    number = _peek_number(ctx)
    journal_file.journal_rows(ctx, selection.postings, number)
    return Plan(postings=selection.postings, omitted=selection.omitted, up_to=up_to,
                include_opening=include_opening, line_count=lines, debit_total=debit,
                credit_total=credit, file_name=journal_file.free_name(f"ledger-{number}"), number=number)


def _read_set(ctx: Ctx, plan: Plan) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = [("company", ctx.company_id), ("posting_chain_head", ctx.company_id)]
    rows += [("posting", p["id"]) for p in plan.postings]
    posting_ids = [p["id"] for p in plan.postings]
    rows += [("party", str(r[0])) for r in ctx.conn.execute(
        select(m.ledger_entry.c.party_id).where(
            m.ledger_entry.c.posting_id.in_(posting_ids),
            m.ledger_entry.c.party_id.isnot(None)).distinct()).all()]
    rows += [("account", str(r[0])) for r in ctx.conn.execute(
        select(m.ledger_entry.c.account_id).where(
        m.ledger_entry.c.posting_id.in_(posting_ids)).distinct()).all()]
    rows += [("ll_batch", str(r[0])) for r in ctx.conn.execute(select(t.batch.c.id).where(
        t.batch.c.company_id == ctx.company_id)).all()]
    rows += [("ll_batch_posting", str(r[0])) for r in ctx.conn.execute(
        select(t.batch_posting.c.id).where(
            t.batch_posting.c.company_id == ctx.company_id)).all()]
    rows += [("account_map", str(r[0])) for r in ctx.conn.execute(
        select(m.account_map.c.id).where(
            m.account_map.c.company_id == ctx.company_id)).all()]
    return rows


class MakeBatch(Input):
    up_to: date | None = Field(default=None, description="Postings on or before this date. Today when left out.")
    include_opening: bool = Field(default=False,
                                  description="true only if opening postings go in this batch too.")


def _show_plan(shown: Shown, plan: Plan) -> None:
    first = min(p["posting_date"] for p in plan.postings)
    last = max(p["posting_date"] for p in plan.postings)
    shown.line("Postings", f"{len(plan.postings)} postings, {plan.line_count} lines")
    shown.line("Dates", f"{first.isoformat()} to {last.isoformat()}")
    shown.line("Debits", shown.amount(plan.debit_total, "debits"))
    shown.line("Credits", shown.amount(plan.credit_total, "credits"))
    for kind, count in sorted(plan.omitted.items()):
        shown.line("Left out", f"{count} {_omitted_words(kind)}")
    shown.line("File", plan.file_name)


def preview_make(ctx: Ctx, inp: MakeBatch) -> Preview:
    plan = _plan(ctx, inp.up_to or ctx.today, inp.include_opening)
    shown = Shown(ctx.currency)
    shown.title("Make a journal file for QuickBooks Online")
    _show_plan(shown, plan)
    shown.book("Nothing is posted. Confirm the batch once the file is imported.")
    return Preview(shown.card(), state_token(ctx.company_id, inp.up_to, inp.include_opening,
                                             *[p["id"] for p in plan.postings]))


def read_set_make(ctx: Ctx, inp: MakeBatch) -> list[tuple[str, str]]:
    return _read_set(ctx, _plan(ctx, inp.up_to or ctx.today, inp.include_opening))


def commit_make(ctx: Ctx, inp: MakeBatch, key: str) -> Result:
    ledger.lock_chain(ctx)
    plan = _plan(ctx, inp.up_to or ctx.today, inp.include_opening)
    number = next_number(ctx, "LB", ctx.today)
    rows, debit, credit = journal_file.journal_rows(ctx, plan.postings, number)
    payload = journal_file.zip_bytes(journal_file.csv_bytes(rows), f"journal-{number}.csv")
    file_name = journal_file.publish_zip(f"ledger-{number}", payload)
    batch_id = new_id()
    first = min(p["posting_date"] for p in plan.postings)
    last = max(p["posting_date"] for p in plan.postings)
    ctx.conn.execute(t.batch.insert().values(
        id=batch_id, company_id=ctx.company_id, number=number, status="generated",
        first_date=first, last_date=last, posting_count=len(plan.postings),
        debit_total=format(debit, "f"), credit_total=format(credit, "f"), file_name=file_name,
        digest=journal_file.digest_of(payload), export_count=1, confirmed_on=None, confirmed_by=None,
        operation_key=key, created_at=now()))
    for posting in plan.postings:
        ctx.conn.execute(t.batch_posting.insert().values(
            id=new_id(), company_id=ctx.company_id, batch_id=batch_id, posting_id=posting["id"]))
    audit(ctx, "make_ledger_batch", "ll_batch", batch_id,
          detail={"number": number, "file_name": file_name, "postings": len(plan.postings)})
    data = {"number": number, "status": "generated", "file_name": file_name,
            "postings": len(plan.postings), "lines": len(rows),
            "debits": format(debit, "f"), "credits": format(credit, "f"),
            "from_date": first.isoformat(), "to_date": last.isoformat()}
    return Result(f"Made journal file {file_name} with {len(plan.postings)} postings. "
                  f"Confirm the batch once it is imported.", data)


def _batch(ctx: Ctx, said: str) -> dict:
    wanted = said.strip().upper()
    row = ctx.conn.execute(select(t.batch).where(
        t.batch.c.company_id == ctx.company_id, t.batch.c.number == wanted)).mappings().first()
    if row is None:
        raise Refusal(f"There is no batch {said.strip()}.", "ll_unknown_batch", field="batch")
    return dict(row)


def _batch_postings(ctx: Ctx, batch: dict) -> list[dict]:
    return [dict(r) for r in ctx.conn.execute(
        select(m.posting)
        .join(t.batch_posting, t.batch_posting.c.posting_id == m.posting.c.id)
        .where(t.batch_posting.c.company_id == ctx.company_id,
               t.batch_posting.c.batch_id == batch["id"])
        .order_by(m.posting.c.seq)).mappings()]


class BatchInput(Input):
    batch: str = Field(description="Batch number, e.g. LB-2026-00001.")


def preview_confirm(ctx: Ctx, inp: BatchInput) -> Preview:
    batch = _batch(ctx, inp.batch)
    if batch["status"] == "confirmed":
        raise Refusal(f"Batch {batch['number']} is already confirmed.", "ll_batch_confirmed")
    shown = Shown(ctx.currency)
    shown.title("Confirm a journal import")
    shown.line("Batch", batch["number"])
    shown.line("File", batch["file_name"])
    shown.book("Nothing is posted.")
    return Preview(shown.card(), state_token(batch["id"], batch["status"]))


def read_set_confirm(ctx: Ctx, inp: BatchInput) -> list[tuple[str, str]]:
    return [("ll_batch", _batch(ctx, inp.batch)["id"])]


def commit_confirm(ctx: Ctx, inp: BatchInput, key: str) -> Result:
    batch = _batch(ctx, inp.batch)
    if batch["status"] == "confirmed":
        raise Refusal(f"Batch {batch['number']} is already confirmed.", "ll_batch_confirmed")
    saved = ctx.conn.execute(t.batch.update().where(
        t.batch.c.company_id == ctx.company_id, t.batch.c.id == batch["id"],
        t.batch.c.status == "generated").values(
        status="confirmed", confirmed_on=ctx.today, confirmed_by=ctx.actor)
        .returning(t.batch)).mappings().first()
    if saved is None:
        raise Refusal(f"Batch {batch['number']} is already confirmed.", "ll_batch_confirmed")
    audit(ctx, "confirm_ledger_batch", "ll_batch", batch["id"], detail={"number": batch["number"]})
    return Result(f"Confirmed batch {batch['number']}.",
                  {"number": batch["number"], "status": "confirmed",
                   "confirmed_on": ctx.today.isoformat(), "confirmed_by": ctx.actor})


def _numberings(ctx: Ctx, batch: dict, postings: list[dict]) -> Iterator[list[str]]:
    """The Journal Nos. the batch's file may hold: as the file on disk says, then as a file is numbered now,
    then as batches already written were."""
    saved = journal_file.saved_numbers(ctx, batch, postings)
    if saved is not None:
        yield saved
    number = batch["number"]
    yield journal_file.journal_numbers(ctx, postings, number)
    yield journal_file.journal_numbers(ctx, postings, number, earlier=False)
    yield journal_file.journal_numbers(ctx, postings, number, shared=True)


def _as_written(ctx: Ctx, batch: dict,
                postings: list[dict]) -> tuple[list[str], bytes, Decimal, Decimal] | None:
    """The numbering under which the batch's file comes out byte for byte as first written, with that file
    and its totals, or None when none does."""
    for numbers in _numberings(ctx, batch, postings):
        rows, debit, credit = journal_file.journal_rows(ctx, postings, batch["number"], numbers)
        payload = journal_file.zip_bytes(journal_file.csv_bytes(rows), f"journal-{batch['number']}.csv")
        if journal_file.digest_of(payload) == batch["digest"]:
            return numbers, payload, debit, credit
    return None


def _rebuild(ctx: Ctx, batch: dict) -> tuple[bytes, Decimal, Decimal]:
    """The batch's file again, byte for byte as first written, or a refusal."""
    written = _as_written(ctx, batch, _batch_postings(ctx, batch))
    if written is None:
        raise Refusal(f"Batch {batch['number']} would not come out the same; nothing was written.",
                      "ll_batch_changed")
    return written[1:]


def _shown_numbers(ctx: Ctx, batch: dict, postings: list[dict]) -> tuple[list[str], bool]:
    """The batch's Journal Nos., and whether they are known to be the ones its file holds. The saved file
    says it even after the books' names changed; without it, the numbering that gives the same file. When
    neither is left, the numbering of today, which may not be what the file held."""
    saved = journal_file.saved_numbers(ctx, batch, postings)
    if saved is not None:
        return saved, True
    written = _as_written(ctx, batch, postings)
    if written is not None:
        return written[0], True
    return journal_file.journal_numbers(ctx, postings, batch["number"]), False


def preview_again(ctx: Ctx, inp: BatchInput) -> Preview:
    batch = _batch(ctx, inp.batch)
    _payload, debit, credit = _rebuild(ctx, batch)
    shown = Shown(ctx.currency)
    shown.title("Write a journal file again")
    shown.line("Batch", batch["number"])
    shown.line("Warning", AGAIN_WARNING)
    shown.line("Debits", shown.amount(debit, "debits"))
    shown.line("Credits", shown.amount(credit, "credits"))
    shown.book("Nothing is posted.")
    return Preview(shown.card(), state_token(batch["id"], batch["export_count"], batch["digest"]))


def read_set_again(ctx: Ctx, inp: BatchInput) -> list[tuple[str, str]]:
    batch = _batch(ctx, inp.batch)
    plan_rows = [("ll_batch", batch["id"])]
    plan_rows += [("posting", p["id"]) for p in _batch_postings(ctx, batch)]
    plan_rows += [("account_map", str(r[0])) for r in ctx.conn.execute(
        select(m.account_map.c.id).where(
            m.account_map.c.company_id == ctx.company_id)).all()]
    return plan_rows


def commit_again(ctx: Ctx, inp: BatchInput, key: str) -> Result:
    batch = _batch(ctx, inp.batch)
    payload, _debit, _credit = _rebuild(ctx, batch)
    count = batch["export_count"] + 1
    # The name's number skips names already taken; the count rises by one whatever name is used.
    suffix = count
    while (journal_file.data_root() / "exports" / f"ledger-{batch['number']}-again-{suffix}.zip").exists():
        suffix += 1
    file_name = journal_file.publish_zip(f"ledger-{batch['number']}-again-{suffix}", payload)
    ctx.conn.execute(t.batch.update().where(
        t.batch.c.company_id == ctx.company_id, t.batch.c.id == batch["id"]).values(
        export_count=count, file_name=file_name))
    audit(ctx, "export_ledger_batch_again", "ll_batch", batch["id"],
          detail={"number": batch["number"], "file_name": file_name})
    return Result(f"Wrote {file_name} again for batch {batch['number']}.",
                  {"number": batch["number"], "file_name": file_name, "export_count": count,
                   "status": batch["status"]})


class ListBatches(Input):
    pass


def _batch_summary(batch: dict) -> dict:
    return {"number": batch["number"], "from_date": batch["first_date"].isoformat(),
            "to_date": batch["last_date"].isoformat(), "postings": batch["posting_count"],
            "status": batch["status"], "exports": batch["export_count"],
            "file_name": batch["file_name"]}


def run_list_batches(ctx: Ctx, inp: ListBatches) -> Result:
    rows = [dict(r) for r in ctx.conn.execute(select(t.batch).where(
        t.batch.c.company_id == ctx.company_id)
        .order_by(t.batch.c.created_at.desc(), t.batch.c.number.desc())).mappings()]
    batches = [_batch_summary(r) for r in rows]
    lines = [f"Ledger batches shown: {len(batches)}."]
    lines += [f"{r['number']} ({r['from_date']} to {r['to_date']}), {r['postings']} postings, "
              f"{r['status']}, {r['exports']} exports, {r['file_name']}" for r in batches]
    return Result("\n".join(lines), {"batches": batches})


def run_get_batch(ctx: Ctx, inp: BatchInput) -> Result:
    batch = _batch(ctx, inp.batch)
    postings = _batch_postings(ctx, batch)
    numbers, checked = _shown_numbers(ctx, batch, postings)
    shown_postings = []
    for posting, number in zip(postings, numbers):
        shown_postings.append({
            "document": number,
            "date": posting["posting_date"].isoformat(),
            "voucher_type": posting["voucher_type"]})
    summary = _batch_summary(batch)
    lines = [f"Batch {batch['number']}: {batch['posting_count']} postings, {batch['status']}, "
             f"file {batch['file_name']}."]
    data = {**summary, "postings": shown_postings}
    if not checked:
        warning = (f"The file {batch['file_name']} is gone or changed, so the numbers below could not be "
                   f"checked against the file and may differ from what was imported.")
        lines.append(warning)
        data.update(numbers_checked=False, warning=warning)
    lines += [f"{p['document']} on {p['date']}" for p in shown_postings]
    return Result("\n".join(lines), data)


CONTRACTS = [
    WriteContract("make_ledger_batch", "ledger_link", "write",
                  "Make a journal file of the postings not yet in a batch, for QuickBooks Online.",
                  MakeBatch, preview=preview_make, commit=commit_make, read_set=read_set_make,
                  find_by_operation_key=lambda ctx, key: committed_result(
                      ctx, key, contract="make_ledger_batch"),
                  moves_money=False, policy_class="ask"),
    WriteContract("confirm_ledger_batch", "ledger_link", "write",
                  "Confirm that a journal file was imported into QuickBooks Online.",
                  BatchInput, preview=preview_confirm, commit=commit_confirm,
                  read_set=read_set_confirm,
                  find_by_operation_key=lambda ctx, key: committed_result(
                      ctx, key, contract="confirm_ledger_batch"),
                  moves_money=False, policy_class="ask"),
    WriteContract("export_ledger_batch_again", "ledger_link", "write",
                  "Write a batch's journal file again. Use it only when the first import failed.",
                  BatchInput, preview=preview_again, commit=commit_again, read_set=read_set_again,
                  find_by_operation_key=lambda ctx, key: committed_result(
                      ctx, key, contract="export_ledger_batch_again"),
                  moves_money=False, policy_class="ask"),
    Contract("list_ledger_batches", "ledger_link", "read",
             "List ledger batches, newest first.", ListBatches, run=run_list_batches),
    Contract("get_ledger_batch", "ledger_link", "read",
             "Show one ledger batch and its postings by document number.",
             BatchInput, run=run_get_batch),
]

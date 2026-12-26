"""Pay runs: import one balanced voucher at the provider's amounts, list and show runs, reverse one."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from pydantic import Field
from sqlalchemy import func, select

from erpclaw_core import ledger, models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import (ApprovalNeeds, Contract, Input, Preview, Result, Shown,
                                    WriteContract, state_token)
from erpclaw_core.integration import link_external, payload as staged_payload, stage_inbound
from erpclaw_core.money import canonical, fmt, quantize, to_decimal
from erpclaw_core.numbering import next_number
from erpclaw_core.outcomes import committed_result
from erpclaw_core.plugins import call_service
from erpclaw_core.previews import show_budget_rows

from .. import settlement
from .. import tables as t

ZERO = Decimal(0)
PLAIN_AMOUNT = re.compile(r"[0-9]+(\.[0-9]*)?|\.[0-9]+")


@dataclass
class SourceLine:
    number: int
    code: str
    debit: str
    credit: str


@dataclass
class Plan:
    provider: str
    run_id: str
    pay_date: date
    period_start: date
    period_end: date
    lines: list[SourceLine]
    accounts: list[dict] = field(default_factory=list)  # summed by account, first-appearance order
    debit_total: Decimal = ZERO
    credit_total: Decimal = ZERO
    map_row: dict | None = None
    digest: str = ""
    net_pay: dict | None = None
    code_account: dict[str, str] = field(default_factory=dict)
    near: list[dict] = field(default_factory=list)  # standing runs of this time, under any name


class TypedLine(Input):
    code: str = Field(min_length=1, max_length=40)
    debit: str | None = Field(default=None, description="Debit amount as exact text, or left out.")
    credit: str | None = Field(default=None, description="Credit amount as exact text, or left out.")


class ImportPayRun(Input):
    provider: str = Field(min_length=1, max_length=60)
    run_id: str = Field(min_length=1, max_length=60, description="The provider's own run identifier.")
    pay_date: date
    period_start: date
    period_end: date
    file: str | None = Field(
        default=None,
        description="A held CSV file's name, with its column names. movein_files shows the columns and rows of a "
                    "held file.")
    code_column: str | None = None
    debit_column: str | None = None
    credit_column: str | None = None
    lines: list[TypedLine] = Field(default_factory=list, max_length=200,
                                   description="Typed lines when no file is named.")
    another_run: bool = Field(default=False, description="Send true when this run has the same pay day, period "
                              "and total as a run in the books but is another group of people.")


def _amount(ctx: Ctx, text: str | None, number: int) -> Decimal:
    """One side as given, at the books currency's precision; empty is zero."""
    if text is None or not str(text).strip():
        return ZERO
    said = str(text).strip()
    value = Decimal(said) if PLAIN_AMOUNT.fullmatch(said) else None
    if value is None:
        raise Refusal(f"Line {number} is not an amount in {ctx.currency}.", "pay_bad_amount",
                      field="lines")
    try:
        scaled = quantize(value, ctx.currency)
    except InvalidOperation:
        scaled = None
    if scaled != value:
        raise Refusal(f"Line {number} is not an amount in {ctx.currency}.", "pay_bad_amount",
                      field="lines")
    return value


def _source_lines(ctx: Ctx, inp: ImportPayRun) -> list[SourceLine]:
    if inp.file:
        if inp.lines:
            raise Refusal("Name a held file or type the lines, not both.", "pay_bad_source",
                          field="file")
        if not (inp.code_column and inp.debit_column and inp.credit_column):
            raise Refusal("Name the code, debit and credit columns of the file.", "pay_bad_source",
                          field="file")
        found = call_service(ctx, "payroll_import", "move_in.read_csv", {"file": inp.file})
        header = found["header"]

        def column(name: str) -> str:
            stripped = name.strip()
            if stripped not in header:
                raise Refusal(f"There is no column called {stripped} in {inp.file}.",
                              "pay_unknown_column", field="file")
            return stripped

        code_col, debit_col, credit_col = (column(inp.code_column), column(inp.debit_column),
                                           column(inp.credit_column))
        return [SourceLine(row["number"], row["cells"].get(code_col, ""),
                           row["cells"].get(debit_col, ""), row["cells"].get(credit_col, ""))
                for row in found["rows"]]
    if not inp.lines:
        raise Refusal("Name a held file or type the lines.", "pay_bad_source", field="lines")
    return [SourceLine(n, line.code, line.debit or "", line.credit or "")
            for n, line in enumerate(inp.lines, 1)]


def _spelled(ctx: Ctx, amount: Decimal) -> str:
    """One side's stored spelling; an empty or zero side is empty."""
    return canonical(amount, ctx.currency) if amount else ""


def _canonical_digest(pay_date: str, period_start: str, period_end: str, lines: list[list[str]]) -> str:
    body = {"pay_date": pay_date, "period_start": period_start, "period_end": period_end, "lines": lines}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def _source_rows(lines: list[SourceLine]) -> list[list[str]]:
    return [[ln.code.strip(), ln.debit, ln.credit] for ln in lines]


def _imported_on(ctx: Ctx, run: dict, kept: dict) -> str:
    """The company's day of the import, as kept with the source; a run kept without it answers by the day
    its row was saved, on the company's calendar."""
    if "imported_on" in kept:
        return kept["imported_on"]
    zone = ctx.extra.get("time_zone")
    return run["created_at"].astimezone(ZoneInfo(zone) if zone else None).date().isoformat()


def _existing(ctx: Ctx, provider: str, run_id: str) -> dict | None:
    row = ctx.conn.execute(select(t.pay_run).where(
        t.pay_run.c.company_id == ctx.company_id, t.pay_run.c.provider == provider,
        t.pay_run.c.run_id == run_id)).mappings().first()
    return dict(row) if row is not None else None


MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
NEAR_DAYS = 3  # a period whose two ends are each at most this far from the run's ends is the same time
SHOWN_NEAR = 5


def _day(day: date) -> str:
    return f"{day.day} {MONTHS[day.month - 1]} {day.year}"


def _period(start: date, end: date) -> str:
    if (start.year, start.month) == (end.year, end.month):
        return f"{start.day} to {end.day} {MONTHS[end.month - 1]}"
    if start.year == end.year:
        return f"{start.day} {MONTHS[start.month - 1]} to {end.day} {MONTHS[end.month - 1]}"
    return f"{_day(start)} to {_day(end)}"


def _near_runs(ctx: Ctx, inp: ImportPayRun, total: Decimal) -> list[dict]:
    """The standing runs of this time under any provider: the same pay day, or a period whose two ends are each
    at most three days away. A run that was taken back does not count. The same pay day, period and total is
    refused unless the caller says it is another run."""
    near = []
    for row in ctx.conn.execute(select(t.pay_run).where(
            t.pay_run.c.company_id == ctx.company_id, t.pay_run.c.status == "posted")
            .order_by(t.pay_run.c.pay_date, t.pay_run.c.number)).mappings():
        same_day = row["pay_date"] == inp.pay_date
        close = (abs((row["period_start"] - inp.period_start).days) <= NEAR_DAYS
                 and abs((row["period_end"] - inp.period_end).days) <= NEAR_DAYS)
        if not (same_day or close):
            continue
        run = dict(row)
        if (same_day and row["period_start"] == inp.period_start and row["period_end"] == inp.period_end
                and to_decimal(row["total"]) == total and not inp.another_run):
            raise Refusal(
                f"This run is in the books already: {row['number']} of {row['provider']}, pay day "
                f"{_day(row['pay_date'])}, period {_period(row['period_start'], row['period_end'])}, "
                f"total {fmt(total, ctx.currency)}. If it is another group of people, send another_run.",
                "pay_run_in_books", field="another_run")
        near.append(run)
    return near


def _check_repeat(ctx: Ctx, inp: ImportPayRun, digest: str) -> None:
    existing = _existing(ctx, inp.provider, inp.run_id)
    if existing is None:
        return
    body = staged_payload(ctx, existing["digest"])
    # Respell the kept lines, so the same amounts written another way are the same run.
    kept = _canonical_digest(body["pay_date"], body["period_start"], body["period_end"], [
        [code, *(_spelled(ctx, Decimal(side)) if side else "" for side in sides)]
        for code, *sides in body["lines"]])
    if existing["status"] == "reversed":  # the run id stays used
        raise Refusal(f"{existing['number']} was taken back. Import it again under a new run number.",
                      "pay_run_exists" if kept == digest else "pay_run_changed")
    if kept == digest:
        raise Refusal(f"{inp.provider} run {inp.run_id} is already imported as {existing['number']}; "
                      f"nothing was changed.", "pay_run_exists")
    raise Refusal(f"{inp.provider} run {inp.run_id} was imported on "
                  f"{_imported_on(ctx, existing, body)} with other figures. Reverse it and import the "
                  f"corrected run under a new run id.", "pay_run_changed")


def _current_map(ctx: Ctx, provider: str) -> dict | None:
    row = ctx.conn.execute(select(t.pay_map).where(
        t.pay_map.c.company_id == ctx.company_id, t.pay_map.c.provider == provider)
        .order_by(t.pay_map.c.version.desc())).mappings().first()
    return dict(row) if row is not None else None


def _plan(ctx: Ctx, inp: ImportPayRun) -> Plan:
    parsed: list[tuple[SourceLine, Decimal, Decimal]] = []
    for said in _source_lines(ctx, inp):
        debit = _amount(ctx, said.debit, said.number)
        credit = _amount(ctx, said.credit, said.number)
        parsed.append((SourceLine(said.number, said.code, _spelled(ctx, debit), _spelled(ctx, credit)),
                       debit, credit))
    lines = [line for line, _, _ in parsed]
    digest = _canonical_digest(inp.pay_date.isoformat(), inp.period_start.isoformat(),
                               inp.period_end.isoformat(), _source_rows(lines))
    _check_repeat(ctx, inp, digest)
    for line, debit, credit in parsed:
        if (debit == 0) == (credit == 0):  # one side must hold an amount; 0.00 in the other is empty
            raise Refusal(f"Line {line.number} needs a debit or a credit.", "pay_bad_line",
                          field="lines")
    debit_total = sum((d for _, d, _ in parsed), ZERO)
    credit_total = sum((c for _, _, c in parsed), ZERO)
    if debit_total != credit_total:
        raise Refusal(f"The run does not balance: debits {canonical(debit_total, ctx.currency)}, "
                      f"credits {canonical(credit_total, ctx.currency)}.", "pay_not_balanced")
    near = _near_runs(ctx, inp, debit_total)
    map_row = _current_map(ctx, inp.provider)
    mapping: dict[str, dict] = {}
    if map_row is not None:
        mapping = {r["code"]: dict(r) for r in ctx.conn.execute(
            select(t.pay_map_line.c.code, t.pay_map_line.c.is_net_pay, m.account).join(
                m.account, m.account.c.id == t.pay_map_line.c.account_id)
            .where(t.pay_map_line.c.company_id == ctx.company_id,
                   t.pay_map_line.c.map_id == map_row["id"])).mappings()}
    missing = sorted({ln.code.strip() for ln in lines if ln.code.strip() not in mapping})
    if missing:
        has_map = [r[0] for r in ctx.conn.execute(select(t.pay_map.c.provider).where(
            t.pay_map.c.company_id == ctx.company_id).distinct().order_by(t.pay_map.c.provider)).all()]
        where = (f" These books have a map for: {', '.join(has_map)}." if map_row is None and has_map else "")
        raise Refusal(f"Codes {', '.join(missing)} are not in the {inp.provider} map; "
                      f"add them with set_payroll_map first.{where}", "pay_unmapped")
    summed: dict[str, dict] = {}
    order: list[str] = []
    code_account: dict[str, str] = {}
    for line, debit, credit in parsed:
        row = mapping[line.code.strip()]
        account_id = row["id"]
        code_account[line.code.strip()] = account_id
        if account_id not in summed:
            summed[account_id] = {"account_id": account_id, "number": row["number"],
                                  "name": row["name"], "root_type": row["root_type"],
                                  "debit": ZERO, "credit": ZERO}
            order.append(account_id)
        summed[account_id]["debit"] += debit
        summed[account_id]["credit"] += credit
    accounts = [summed[aid] for aid in order]
    # The clearing account the bank debit clears is the one the approved map marks as net pay.
    # No mark, or a marked account this run does not credit, names no next step rather than guess.
    marked = {row["id"] for row in mapping.values() if row.get("is_net_pay")}
    credited = [a for a in accounts if a["account_id"] in marked and a["credit"] > 0]
    net_pay = credited[0] if len(credited) == 1 else None
    return Plan(provider=inp.provider, run_id=inp.run_id, pay_date=inp.pay_date,
                period_start=inp.period_start, period_end=inp.period_end, lines=lines,
                accounts=accounts, debit_total=debit_total, credit_total=credit_total,
                map_row=map_row, digest=digest, net_pay=net_pay, code_account=code_account, near=near)


def _ledger_lines(plan: Plan) -> list[ledger.Line]:
    """One line per account and side at the given sums: an account with both sides is not netted."""
    out = []
    for account in plan.accounts:
        if account["debit"]:
            out.append(ledger.Line(account_id=account["account_id"], debit=account["debit"]))
        if account["credit"]:
            out.append(ledger.Line(account_id=account["account_id"], credit=account["credit"]))
    return out


def _budget_preview(ctx: Ctx, plan: Plan) -> dict:
    lines = [{"account_id": ln.account_id, "date": plan.pay_date.isoformat(),
              "debit": str(ln.debit), "credit": str(ln.credit)} for ln in _ledger_lines(plan)]
    try:
        return call_service(ctx, "payroll_import", "budgets.spend_left", {"lines": lines, "warn_only": True})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled" or exc.data.get("plugin") != "budgets":
            raise
        return {"rows": [], "read_set": [], "asks": False}


def preview_import(ctx: Ctx, inp: ImportPayRun) -> Preview:
    plan = _plan(ctx, inp)
    lines = _ledger_lines(plan)
    ledger.check_post(ctx, plan.pay_date, "payroll_run", None, lines)
    shown = Shown(ctx.currency)
    shown.title("Import a pay run")
    shown.line("Provider run", f"{plan.provider} {plan.run_id}")
    shown.line("Pay date", plan.pay_date.isoformat())
    shown.line("Period", f"{plan.period_start.isoformat()} to {plan.period_end.isoformat()}")
    if plan.map_row is not None:
        shown.line("Map version", str(plan.map_row["version"]))
    for account in plan.accounts:
        shown.line(f"{account['number']} {account['name']}",
                   f"debit {shown.amount(account['debit'])}, "
                   f"credit {shown.amount(account['credit'])}")
    shown.line("Total", shown.amount(plan.debit_total))
    for run in plan.near[:SHOWN_NEAR]:
        shown.line("Pay run", f"In the books for this time: {run['number']} of {run['provider']}, pay day "
                              f"{_day(run['pay_date'])}, {shown.amount(to_decimal(run['total']))}.")
    if len(plan.near) > SHOWN_NEAR:
        shown.line("Pay run", f"and {len(plan.near) - SHOWN_NEAR} more")
    if plan.net_pay is not None:
        shown.line("Next step", f"When the provider's bank debit comes in, enter it against "
                                f"{plan.net_pay['number']} {plan.net_pay['name']}, so wages count once. "
                                f"Then link that entry to this pay run.")
    for ln in lines:
        account = next(a for a in plan.accounts if a["account_id"] == ln.account_id)
        side, value = ("Debit", ln.debit) if ln.debit else ("Credit", ln.credit)
        shown.book(f"{side} {account['number']} {account['name']} "
                   f"{shown.amount(value)} {ctx.currency}.")
    budget = _budget_preview(ctx, plan)
    show_budget_rows(shown, budget["rows"])
    return Preview(shown.card(), state_token(inp.provider, inp.run_id, plan.digest),
                   needs=ApprovalNeeds(amount=plan.debit_total), policy_class="ask" if budget["asks"] else None)


def read_set_import(ctx: Ctx, inp: ImportPayRun) -> list[tuple[str, str]]:
    plan = _plan(ctx, inp)
    rows = [("company", ctx.company_id)]
    if plan.map_row is not None:
        rows.append(("pay_map", plan.map_row["id"]))
    rows += [("account", a["account_id"]) for a in plan.accounts]
    rows += [("pay_run", str(r[0])) for r in ctx.conn.execute(select(t.pay_run.c.id).where(
        t.pay_run.c.company_id == ctx.company_id, t.pay_run.c.provider == inp.provider)).all()]
    rows += [("pay_run", run["id"]) for run in plan.near if run["provider"] != inp.provider]
    rows.extend(map(tuple, _budget_preview(ctx, plan)["read_set"]))
    return rows


def commit_import(ctx: Ctx, inp: ImportPayRun, key: str) -> Result:
    plan = _plan(ctx, inp)
    assert plan.map_row is not None
    number = next_number(ctx, "PR", plan.pay_date)
    run_pk = new_id()
    total = canonical(plan.debit_total, ctx.currency)
    posting = ledger.post(ctx, plan.pay_date, "payroll_run", run_pk, _ledger_lines(plan),
                          memo=f"{plan.provider} run {plan.run_id}")
    try:
        call_service(ctx, "payroll_import", "budgets.check_spend", {
            "posting_ids": [posting.posting_id], "operation_key": key, "document": number, "warn_only": True})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled" or exc.data.get("plugin") != "budgets":
            raise
    link_external(ctx, plan.provider, "payroll_run", run_pk, plan.run_id)
    staged = stage_inbound(ctx, plan.provider, "payroll_run", plan.run_id, {
        "digest": plan.digest, "pay_date": plan.pay_date.isoformat(),
        "period_start": plan.period_start.isoformat(), "period_end": plan.period_end.isoformat(),
        "lines": _source_rows(plan.lines), "imported_on": ctx.today.isoformat()})
    ctx.conn.execute(t.pay_run.insert().values(
        id=run_pk, company_id=ctx.company_id, provider=plan.provider, run_id=plan.run_id,
        number=number, pay_date=plan.pay_date, period_start=plan.period_start,
        period_end=plan.period_end, map_id=plan.map_row["id"], map_version=plan.map_row["version"],
        total=total, digest=staged["payload_digest"],
        posting_id=posting.posting_id, reversal_posting_id=None, status="posted",
        operation_key=key, created_at=now()))
    for n, parsed in enumerate(plan.lines, 1):
        ctx.conn.execute(t.pay_run_line.insert().values(
            id=new_id(), company_id=ctx.company_id, run_pk=run_pk, line_no=n,
            code=parsed.code.strip(), account_id=plan.code_account[parsed.code.strip()],
            debit=canonical(_amount(ctx, parsed.debit, parsed.number), ctx.currency),
            credit=canonical(_amount(ctx, parsed.credit, parsed.number), ctx.currency)))
    audit(ctx, "import_pay_run", "pay_run", run_pk,
          detail={"number": number, "provider": plan.provider, "run_id": plan.run_id})
    data = {"number": number, "provider": plan.provider, "run_id": plan.run_id,
            "status": "posted", "total": total,
            "map_version": plan.map_row["version"],
            "pay_date": plan.pay_date.isoformat()}
    return Result(f"Imported pay run {plan.run_id} as {number}: debits and credits "
                  f"{total} {ctx.currency}.", data)



class ListPayRuns(Input):
    provider: str | None = None
    status: str | None = None


def _run_summary(run: dict) -> dict:
    return {"number": run["number"], "provider": run["provider"], "run_id": run["run_id"],
            "pay_date": run["pay_date"].isoformat(), "period_start": run["period_start"].isoformat(),
            "period_end": run["period_end"].isoformat(), "total": run["total"],
            "status": run["status"]}


def _empty_list(ctx: Ctx, inp: ListPayRuns) -> str:
    """An empty list says whose runs these books have, so a wrong company name is seen."""
    named = [r[0] for r in ctx.conn.execute(select(t.pay_run.c.provider).where(
        t.pay_run.c.company_id == ctx.company_id).distinct().order_by(t.pay_run.c.provider)).all()]
    if not inp.provider:
        if not named:
            return "These books have no pay runs yet."
        return f"No pay runs with status {inp.status}. These books have runs from: {', '.join(named)}."
    if not named:
        return f"No pay runs from {inp.provider}. These books have no pay runs yet."
    if inp.provider in named:
        return f"No pay runs from {inp.provider} with status {inp.status}. Pay runs shown: 0."
    return f"No pay runs from {inp.provider}. These books have runs from: {', '.join(named)}."


def run_list_runs(ctx: Ctx, inp: ListPayRuns) -> Result:
    query = select(t.pay_run).where(t.pay_run.c.company_id == ctx.company_id)
    if inp.provider:
        query = query.where(t.pay_run.c.provider == inp.provider)
    if inp.status:
        query = query.where(t.pay_run.c.status == inp.status)
    total = ctx.conn.execute(select(func.count()).select_from(query.subquery())).scalar_one()
    rows = [dict(r) for r in ctx.conn.execute(query.order_by(
        t.pay_run.c.created_at.desc(), t.pay_run.c.number.desc()).limit(50)).mappings()]
    accounts = settlement.accounts_of(ctx)
    runs = []
    for r in rows:
        run = _run_summary(r)
        if r["status"] == "posted":
            status = settlement.payment_status(ctx, accounts, r["id"])
            run.update(paid=status["paid"], accounts=status["accounts"])
        runs.append(run)
    of_all = f" of {total}, the newest" if total > len(runs) else ""
    lines = [f"Pay runs shown: {len(runs)}{of_all}."]
    if total == 0:
        lines = [_empty_list(ctx, inp)]
    lines += [f"{r['number']} {r['provider']} run {r['run_id']}, pay date {r['pay_date']}, "
              f"period {r['period_start']} to {r['period_end']}, total {r['total']}, {r['status']}"
              + "".join(f", {a['account']} {a['state']}" for a in r.get("accounts", []))
              for r in runs]
    return Result("\n".join(lines), {"runs": runs, "matching": total})


def _run_row(ctx: Ctx, said: str) -> dict:
    row = ctx.conn.execute(select(t.pay_run).where(
        t.pay_run.c.company_id == ctx.company_id,
        t.pay_run.c.number == said.strip().upper())).mappings().first()
    if row is None:
        named = ctx.conn.execute(select(t.pay_run).where(
            t.pay_run.c.company_id == ctx.company_id,
            t.pay_run.c.run_id == said.strip()).order_by(t.pay_run.c.number)).mappings().all()
        if len(named) > 1:  # two providers may use one id
            runs = ", ".join(f"{r['number']} ({r['provider']})" for r in named)
            raise Refusal(f"More than one provider has a run {said.strip()}: {runs}. "
                          f"Give the pay run number.", "pay_run_ambiguous",
                          options=[r["number"] for r in named])
        row = named[0] if named else None
    if row is None:
        raise Refusal(f"There is no pay run {said}.", "pay_unknown_run", field="run")
    return dict(row)


class GetPayRun(Input):
    run: str = Field(description="Pay run number, e.g. PR-2026-00001.")


def run_get_run(ctx: Ctx, inp: GetPayRun) -> Result:
    run = _run_row(ctx, inp.run)
    lines = [dict(r) for r in ctx.conn.execute(
        select(t.pay_run_line.c.line_no, t.pay_run_line.c.code, t.pay_run_line.c.debit,
               t.pay_run_line.c.credit, m.account.c.number, m.account.c.name)
        .join(m.account, m.account.c.id == t.pay_run_line.c.account_id)
        .where(t.pay_run_line.c.company_id == ctx.company_id, t.pay_run_line.c.run_pk == run["id"])
        .order_by(t.pay_run_line.c.line_no)).mappings()]
    shown_lines = [{"line": r["line_no"], "code": r["code"], "account": r["number"],
                    "name": r["name"], "debit": r["debit"], "credit": r["credit"]} for r in lines]
    posting = ctx.conn.execute(select(m.posting.c.seq).where(
        m.posting.c.id == run["posting_id"])).scalar()
    data = {**_run_summary(run), "map_version": run["map_version"], "posting_id": run["posting_id"],
            "posting_seq": posting, "lines": shown_lines}
    text_lines = [f"Pay run {run['number']} ({run['provider']} run {run['run_id']}): "
                  f"total {run['total']}, {run['status']}, map version {run['map_version']}."]
    text_lines += [f"{r['code']} into {r['account']} {r['name']}: debit {r['debit']}, credit {r['credit']}"
                   for r in shown_lines]
    if run["status"] == "posted":
        status = settlement.payment_status(ctx, settlement.accounts_of(ctx), run["id"])
        data.update(status)
        text_lines += [f"{a['account']} {a['name']}: {a['state']}, paid {a['paid']}, open {a['open']}"
                       for a in status["accounts"]]
        text_lines += [f"Linked {link['entry']} of {link['date']}: {link['amount']} on {link['account']}"
                       for link in status["links"]]
    return Result("\n".join(text_lines), data)


class ReversePayRun(Input):
    run: str = Field(description="Pay run number, e.g. PR-2026-00001.")
    reversal_date: date | None = Field(default=None,
                                       description="Reversal date. Today when left out.")


def _reversal_date(ctx: Ctx, run: dict, asked: date | None) -> date:
    when = asked or ctx.today
    if when < run["pay_date"]:
        raise Refusal(f"The reversal date {when.isoformat()} is before the pay date "
                      f"{run['pay_date'].isoformat()}.", "pay_bad_date", field="reversal_date")
    return when


def _check_links(ctx: Ctx, run: dict) -> None:
    """Refuse while an entry is linked as a payment of the run, also an entry that is undone since: the link still
    names the run for the days the entry stood, and would name a run that is gone."""
    entries = list(dict.fromkeys(r["entry"] for r in settlement.links(ctx, t.pay_run_payment.c.run_pk == run["id"])))
    if entries:
        names = ", ".join(entries)
        links = "link" if len(entries) == 1 else "links"
        raise Refusal(f"{run['number']} is paid by {names}, so it cannot be reversed. Take back the {links} of "
                      f"{names} first, then reverse the pay run.", "held_by_payment")


def preview_reverse(ctx: Ctx, inp: ReversePayRun) -> Preview:
    run = _run_row(ctx, inp.run)
    if run["status"] == "reversed":
        raise Refusal(f"{run['number']} is already reversed.", "pay_run_reversed")
    _check_links(ctx, run)
    when = _reversal_date(ctx, run, inp.reversal_date)
    mirror = ledger.check_reverse(ctx, run["posting_id"], when)
    total = to_decimal(run["total"])
    shown = Shown(ctx.currency)
    shown.title("Reverse a pay run")
    shown.line("Pay run", f"{run['number']} ({run['provider']} run {run['run_id']})")
    shown.line("Reversal date", when.isoformat())
    shown.line("Total", shown.amount(total))
    accounts = {r["id"]: dict(r) for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id,
        m.account.c.id.in_([ln.account_id for ln in mirror]))).mappings()}
    for ln in mirror:
        account = accounts[ln.account_id]
        side, value = ("Debit", ln.debit) if ln.debit else ("Credit", ln.credit)
        shown.book(f"{side} {account['number']} {account['name']} "
                   f"{shown.amount(value)} {ctx.currency}.")
    return Preview(shown.card(), state_token(run["id"], run["status"], when.isoformat()),
                   needs=ApprovalNeeds(amount=total))


def read_set_reverse(ctx: Ctx, inp: ReversePayRun) -> list[tuple[str, str]]:
    run = _run_row(ctx, inp.run)
    return [("pay_run", run["id"]), ("posting", run["posting_id"])]


def commit_reverse(ctx: Ctx, inp: ReversePayRun, key: str) -> Result:
    ledger.lock_chain(ctx)  # so no link can be made between the check and the reversal
    run = _run_row(ctx, inp.run)
    if run["status"] == "reversed":
        raise Refusal(f"{run['number']} is already reversed.", "pay_run_reversed")
    _check_links(ctx, run)
    when = _reversal_date(ctx, run, inp.reversal_date)
    reversal = ledger.reverse(ctx, run["posting_id"], when)
    saved = ctx.conn.execute(t.pay_run.update().where(
        t.pay_run.c.company_id == ctx.company_id, t.pay_run.c.id == run["id"],
        t.pay_run.c.status == "posted").values(
        status="reversed", reversal_posting_id=reversal.posting_id)
        .returning(t.pay_run.c.id)).scalar()
    if saved is None:
        raise Refusal(f"{run['number']} is already reversed.", "pay_run_reversed")
    audit(ctx, "reverse_pay_run", "pay_run", run["id"], detail={"number": run["number"]})
    return Result(f"Reversed pay run {run['number']}.",
                  {"number": run["number"], "status": "reversed",
                   "reversal_posting_id": reversal.posting_id, "date": when.isoformat()})


CONTRACTS = [
    WriteContract("import_pay_run", "payroll_import", "write",
                  "Import a provider's pay run as one balanced entry at the given amounts.",
                  ImportPayRun, preview=preview_import, commit=commit_import,
                  read_set=read_set_import,
                  find_by_operation_key=lambda ctx, key: committed_result(
                      ctx, key, contract="import_pay_run"),
                  moves_money=True, policy_class="ask", amounts=("total",)),
    WriteContract("reverse_pay_run", "payroll_import", "write",
                  "Reverse a pay run with a mirror entry.",
                  ReversePayRun, preview=preview_reverse, commit=commit_reverse,
                  read_set=read_set_reverse,
                  find_by_operation_key=lambda ctx, key: committed_result(
                      ctx, key, contract="reverse_pay_run"),
                  moves_money=True, policy_class="ask", amounts=("total",)),
    Contract("list_pay_runs", "payroll_import", "read",
             "List pay runs, newest first, by provider and status.", ListPayRuns, run=run_list_runs),
    Contract("get_pay_run", "payroll_import", "read",
             "Show one pay run with its lines, map version and posting.", GetPayRun, run=run_get_run),
]

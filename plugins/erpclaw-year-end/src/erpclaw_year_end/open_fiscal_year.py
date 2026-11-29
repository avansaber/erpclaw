"""`open_fiscal_year`: open the next fiscal year with its twelve periods, on an approved card.

Before this, only the set-up opened fiscal years (`setup.open_year`), so books set up in one year refused every
posting dated after the last year they opened. ERPNext's rule (`fiscal_year.py`, `auto_create_fiscal_year`): the
next year starts the day after the last one ends. Here a year opens on a card, one at a time and in order: the year
after the last one in the books, which is also the default when no year is sent. A year already in the books refuses
(`year_exists`); any other year refuses (`year_gap`), naming the next one.

The preview works out the year and its periods read only, as `setup.open_year` lays them; the commit calls
`setup.open_year` itself and checks that it laid the periods the card listed. Nothing is posted.

Approval needs the `close_period` right, as locking periods and closing a year do: the commit checks it on the
person who approves.
"""
from __future__ import annotations

import calendar
import datetime as dt
import hashlib
import json
from dataclasses import dataclass

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import ledger, principals, setup
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract
from erpclaw_core.periods import fiscal_year_bounds

from .lock_periods import RIGHT, _counted, _day, _period_label

NAME = "open_fiscal_year"


class OpenFiscalYear(Input):
    year: int | None = Field(
        default=None,
        description="The fiscal year to open, e.g. 2028; leave it out to open the year after the last one in the books.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Opening a year posts nothing, so it takes no date."""
        return True


@dataclass(frozen=True)
class YearPlan:
    label: int
    start: dt.date
    end: dt.date
    periods: list[tuple[dt.date, dt.date]]  # (first day, last day), in date order
    start_month: int
    last: dict  # the last fiscal year in the books, which the new one follows
    years: list[dict]  # every fiscal year of the company, in date order


def _years(ctx: Ctx) -> list[dict]:
    fy = m.fiscal_year
    return [dict(r) for r in ctx.conn.execute(select(fy).where(
        fy.c.company_id == ctx.company_id).order_by(fy.c.start_date)).mappings()]


def _start_month(ctx: Ctx) -> int:
    return ctx.conn.execute(select(m.company.c.fiscal_year_start_month).where(
        m.company.c.id == ctx.company_id)).scalar_one()


def _months(start: dt.date) -> list[tuple[dt.date, dt.date]]:
    """The twelve calendar-month periods from `start`, as `setup.open_year` lays them."""
    out = []
    for i in range(12):
        month = (start.month - 1 + i) % 12 + 1
        year = start.year + (start.month - 1 + i) // 12
        out.append((dt.date(year, month, 1), dt.date(year, month, calendar.monthrange(year, month)[1])))
    return out


def plan(ctx: Ctx, year: int | None) -> YearPlan:
    """The year to open and its periods, read only; refuses as the card refuses."""
    years = _years(ctx)
    if not years:
        raise Refusal("These books have no fiscal year to follow; setting up the books opens the first one.",
                      "no_year")
    last = years[-1]
    label = last["label"] + 1
    if year is not None and year != label:
        held = next((y for y in years if y["label"] == year), None)
        if held is not None:
            raise Refusal(f"Fiscal year {year} is already in the books: {_day(held['start_date'])} to "
                          f"{_day(held['end_date'])}, {held['status']}.", "year_exists", field="year")
        raise Refusal(f"Fiscal years open one after another, without a gap: the next one is {label}.", "year_gap",
                      field="year", choices=[{"label": f"Fiscal year {label}", "ref": label}])
    month = _start_month(ctx)
    start, end = fiscal_year_bounds(label, month)
    if start != last["end_date"] + dt.timedelta(days=1):  # ERPNext: the next year starts the day after the last ends
        raise Refusal(f"Fiscal year {label} would not start the day after fiscal year {last['label']} ends, on "
                      f"{_day(last['end_date'])}.", "year_gap")
    return YearPlan(label, start, end, _months(start), month, last, years)


def preview_open(ctx: Ctx, inp: OpenFiscalYear) -> Preview:
    p = plan(ctx, inp.year)
    sh = Shown(ctx.currency)
    sh.line("Year", str(p.label))
    sh.line("Dates", f"{_day(p.start)} to {_day(p.end)}")
    sh.line("Periods", f"{_counted(len(p.periods))}, all open")
    for first, last in p.periods:
        sh.line(_period_label({"start_date": first, "end_date": last}), f"{_day(first)} to {_day(last)}")
    sh.book("Nothing is posted.")
    if inp.year is None:
        sh.filled("year", str(p.label), "next",
                  f"{p.label}: you did not send year, and it is the year after {p.last['label']}, "
                  f"the last fiscal year in the books.")
    sh.title("Open a fiscal year")
    token = hashlib.sha256("|".join(
        [str(p.label), str(p.start_month)]
        + [f"{y['id']}:{y['label']}:{y['start_date']}:{y['end_date']}:{y['status']}" for y in p.years]).encode())
    return Preview(sh.card(), token.hexdigest())


def read_set_open(ctx: Ctx, inp: OpenFiscalYear) -> list[tuple[str, str]]:
    """The company (its start month) and every fiscal year: which year is next depends on all of them."""
    return [("company", ctx.company_id)] + [("fiscal_year", y["id"]) for y in _years(ctx)]


def _opened(ctx: Ctx, label: int) -> tuple[dict, list[tuple[dt.date, dt.date]]]:
    fy, fp = m.fiscal_year, m.fiscal_period
    year = dict(ctx.conn.execute(select(fy).where(
        fy.c.company_id == ctx.company_id, fy.c.label == label)).mappings().one())
    periods = [(r["start_date"], r["end_date"]) for r in ctx.conn.execute(select(fp).where(
        fp.c.fiscal_year_id == year["id"], fp.c.status == "open").order_by(fp.c.start_date)).mappings()]
    return year, periods


def _result(p: YearPlan) -> Result:
    text = (f"Opened fiscal year {p.label}, {_day(p.start)} to {_day(p.end)}, with "
            f"{_counted(len(p.periods))}, all open.")
    return Result(text, {"year": p.label, "from": p.start.isoformat(), "to": p.end.isoformat(),
                         "periods": len(p.periods)})


def commit_open(ctx: Ctx, inp: OpenFiscalYear, key: str) -> Result:
    from erpclaw_core.approvals import approver

    who = approver(ctx)
    if who is None:
        raise Refusal("Opening a fiscal year needs an approved card.", "not_approved")
    principals.require(ctx.conn, who, ctx.company_id, RIGHT)
    ledger.lock_chain(ctx)  # the chain head first, as every change of the years and periods
    p = plan(ctx, inp.year)
    setup.open_year(ctx.conn, ctx.company_id, p.label, p.start_month)
    year, periods = _opened(ctx, p.label)
    if (year["start_date"], year["end_date"]) != (p.start, p.end) or periods != p.periods:
        raise Refusal("The fiscal years changed since this card was made; ask again.", "document_changed")
    audit(ctx, NAME, "fiscal_year", year["id"], approval_id=ctx.extra.get("commit"),
          detail={"year": p.label, "from": p.start.isoformat(), "to": p.end.isoformat()})
    return _result(p)


def open_by_key(ctx: Ctx, key: str) -> Result | None:
    """An opened year by its operation key, from its outcome row (a fiscal year carries no key)."""
    outcome = ctx.conn.execute(select(m.operation_outcome).where(
        m.operation_outcome.c.key == key, m.operation_outcome.c.company_id == ctx.company_id)).mappings().first()
    if outcome is None or outcome["status"] != "committed":
        return None
    card = ctx.conn.execute(select(m.approval.c.contract).where(
        m.approval.c.id == outcome["approval_id"])).scalar_one_or_none()
    if card != NAME:
        return None
    stored = json.loads(outcome["result_json"])
    return Result(stored.get("text") or "", stored.get("data") or {})


CONTRACT = WriteContract(
    NAME, "year_end", "write",
    "Open the next fiscal year with its twelve monthly periods, so the books accept postings dated in it.",
    OpenFiscalYear, preview=preview_open, commit=commit_open, find_by_operation_key=open_by_key,
    read_set=read_set_open, moves_money=False,
    no_date_reason={"en": "opening a fiscal year posts nothing to the books."})

"""The exchange revaluation report, offered through `get_report` by the report declaration.

Each revaluation run dated in the window gives one row per stored group, and each reversal dated in the window
gives the same groups again, with before and after swapped and the gain negated. So a window over two periods
counts each move once, and the window's net equals the revaluation lines on the unrealised account in it.

The rows come from this plugin's stored runs only: the balances, the closing rate and the difference each run
wrote, dated by the posting dates of the run's two postings. No rate is looked up again, so a day's rate replaced
later, or a rate typed on the run's card, shows as the run used it. Only runs show: a realised gain on a payment,
a journal on the unrealised account and a year's closing line are not runs.

The stored figures are debit less credit, as the ledger reads them. A row shows the books balance as the owner
reads it, owed and positive on either side, and its gain as the stored difference: a rise of a receivable is a
gain, a rise of a payable a loss.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import or_, select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Result, Shown
from erpclaw_core.declarations import Report
from erpclaw_core.money import fmt, quantize
from erpclaw_core.periods import Period, fiscal_year_bounds, fiscal_year_of, period_for

from . import tables as t

NAME = "exchange_revaluation"
TITLE = "Exchange revaluation"
TEXT_ROWS = 8
ZERO = Decimal(0)


def _window(ctx: Ctx, inp) -> Period:
    """The dates the report covers: the period sent, or this financial year to today. `get_report` refuses a bad
    period before any report runs, so the period here always resolves."""
    start_month = ctx.conn.execute(select(m.company.c.fiscal_year_start_month).where(
        m.company.c.id == ctx.company_id)).scalar_one()
    if inp.period is None:
        start, _ = fiscal_year_bounds(fiscal_year_of(ctx.today, start_month), start_month)
        return Period(start, ctx.today, "this year")
    return period_for(inp.period.kind, ctx.today, start_month, year=inp.period.year, start=inp.period.start,
                      end=inp.period.end)


def _stored(ctx: Ctx, window: Period) -> list[dict]:
    """Each stored group of a run whose posting or reversal is dated in the window, with both posting dates."""
    run, line, acc, party = t.currency_revaluation_run, t.currency_revaluation_line, m.account, m.party
    posted, back = m.posting.alias("posted"), m.posting.alias("back")
    q = (select(run.c.number, posted.c.posting_date.label("run_date"), back.c.posting_date.label("back_date"),
                acc.c.number.label("account"), acc.c.account_type, party.c.name.label("party"), line.c.currency,
                line.c.foreign_balance, line.c.old_books, line.c.closing_rate, line.c.new_books, line.c.difference)
         .select_from(line.join(run, (run.c.id == line.c.run_id) & (run.c.company_id == line.c.company_id))
                      .join(posted, (posted.c.id == run.c.posting_id) & (posted.c.company_id == run.c.company_id))
                      .join(back, (back.c.id == run.c.reversal_posting_id) & (back.c.company_id == run.c.company_id))
                      .join(acc, (acc.c.id == line.c.account_id) & (acc.c.company_id == line.c.company_id))
                      .join(party, (party.c.id == line.c.party_id) & (party.c.company_id == line.c.company_id)))
         .where(line.c.company_id == ctx.company_id,
                or_(posted.c.posting_date.between(window.start, window.end),
                    back.c.posting_date.between(window.start, window.end))))
    return [dict(r) for r in ctx.conn.execute(q).mappings()]


def _rows(ctx: Ctx, window: Period) -> list[dict]:
    """The report's rows: a run's groups on the run's date, and again, turned back, on its reversal's date."""
    rows = []
    for g in _stored(ctx, window):
        owed = -1 if g["account_type"] == "payable" else 1
        before, after = owed * g["old_books"], owed * g["new_books"]
        common = {"run": g["number"], "account": g["account"], "party": g["party"], "currency": g["currency"],
                  "foreign": owed * g["foreign_balance"], "rate": g["closing_rate"]}
        if window.start <= g["run_date"] <= window.end:
            rows.append({**common, "date": g["run_date"], "kind": "revaluation", "before": before, "after": after,
                         "gain": g["difference"]})
        if window.start <= g["back_date"] <= window.end:
            rows.append({**common, "date": g["back_date"], "kind": "reversal", "before": after, "after": before,
                         "gain": -g["difference"]})
    return sorted(rows, key=lambda r: (r["date"], r["run"], r["account"], r["party"]))


def build(ctx: Ctx, inp) -> Result:
    if getattr(inp, "as_of", None) is not None:
        raise Refusal("This report covers a period: send a period, not as_of.", "report_date_unsupported",
                      field="as_of")
    window = _window(ctx, inp)
    rows = _rows(ctx, window)
    home = ctx.currency

    def money(value: Decimal) -> str:
        return format(quantize(value, home), "f")

    total = sum((r["gain"] for r in rows), ZERO)
    data = {"report": NAME, "currency": home, "from": window.start.isoformat(), "to": window.end.isoformat(),
            "total": money(total),
            "rows": [{"date": r["date"].isoformat(), "run": r["run"], "kind": r["kind"], "account": r["account"],
                      "party": r["party"], "transaction_currency": r["currency"],
                      "foreign_balance": format(quantize(r["foreign"], r["currency"]), "f"),
                      "rate": format(r["rate"], "f"), "books_before": money(r["before"]),
                      "books_after": money(r["after"]), "gain": money(r["gain"])} for r in rows]}
    if not rows:
        return Result("No entries in that period.", data)
    sh = Shown(home)
    word = "gain" if total > 0 else "loss" if total < 0 else "gain or loss"
    shown = [sh.amount(abs(total), "total", f"net unrealized {word}")]
    lines = [f"Exchange revaluation {window.start:%d %b %Y} to {window.end:%d %b %Y}: net unrealized {word} "
             f"{shown[0]}."]
    for r in rows[:TEXT_ROWS]:
        of = f"{r['run']} {r['kind']} {r['account']} {r['party']}"
        side = "gain" if r["gain"] > 0 else "loss"
        figures = [sh.amount(r["before"], "row", f"{of} before"), sh.amount(r["after"], "row", f"{of} after"),
                   sh.amount(abs(r["gain"]), "row", f"{of} {side}")]
        shown += figures
        lines.append(f"  {r['date']:%d %b %Y} {of} {fmt(r['foreign'], r['currency'])} {r['currency']} at "
                     f"{format(r['rate'], 'f')}: {figures[0]} to {figures[1]}, {side} {figures[2]}")
    if len(rows) > TEXT_ROWS:
        lines.append(f"plus {len(rows) - TEXT_ROWS} more rows.")
    return Result("\n".join(lines), data, shown, sh.amounts)


REPORTS = [Report(NAME, TITLE, build)]

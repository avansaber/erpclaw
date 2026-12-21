"""What the books hold in assets, and the depreciation planned month by month."""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal
from functools import cache

from sqlalchemy import and_, or_, select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Result, Shown
from erpclaw_core.declarations import Report
from erpclaw_core.money import canonical
from erpclaw_core.periods import period_for

from .schedule import HAS_AMOUNT
from .services import counted_balance, counting_account
from .tables import asset, category, disposal, schedule_line as line

NOTE = ("Cash flow shows the cost cleared in investing when an asset is disposed of; "
        "net change and closing cash reflect the cash received.")


def _bounds(ctx: Ctx, inp):
    if inp.period is None:
        return None, None
    month = ctx.conn.scalar(select(m.company.c.fiscal_year_start_month)
                            .where(m.company.c.id == ctx.company_id))
    try:
        resolved = period_for(inp.period.kind, ctx.today, month, year=inp.period.year,
                              start=inp.period.start, end=inp.period.end)
    except Refusal as exc:
        if exc.code == "bad_period":
            raise Refusal(exc.message, "invalid_period") from None
        raise
    return resolved.start, resolved.end


def _as_of(ctx: Ctx, inp) -> date:
    if inp.as_of is not None:
        return inp.as_of
    _, end = _bounds(ctx, inp)
    return end or ctx.today


def _moved(ctx, table, as_of):
    """Per asset and account, debit less credit from the postings of `table`'s rows and their mirrors dated on or
    before `as_of`; and per asset the accounts those postings credited when first posted."""
    p, le = m.posting, m.ledger_entry
    query = (select(table.c.asset_id, le.c.account_id, le.c.functional_debit, le.c.functional_credit,
                    p.c.reverses_posting_id)
             .select_from(table)
             .join(p, and_(p.c.company_id == table.c.company_id,
                           or_(p.c.id == table.c.posting_id, p.c.id == table.c.reversal_posting_id)))
             .join(le, le.c.posting_id == p.c.id)
             .where(table.c.company_id == ctx.company_id, p.c.posting_date <= as_of))
    moved: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    credited: dict[str, set[str]] = defaultdict(set)
    for row in ctx.conn.execute(query):
        moved[row.asset_id, row.account_id] += row.functional_debit - row.functional_credit
        if row.reverses_posting_id is None and row.functional_credit > 0:
            credited[row.asset_id].add(row.account_id)
    return moved, credited


def _costs(ctx, as_of):
    """Per asset, the date of its cost posting, and the date that posting was reversed when by `as_of`."""
    cost, mirror = m.posting.alias("cost"), m.posting.alias("mirror")
    query = (select(asset.c.id, cost.c.posting_date.label("posted_on"), mirror.c.posting_date.label("reversed_on"))
             .join(cost, and_(cost.c.company_id == asset.c.company_id, cost.c.id == asset.c.source_posting_id))
             .outerjoin(mirror, and_(mirror.c.reverses_posting_id == cost.c.id, mirror.c.posting_date <= as_of))
             .where(asset.c.company_id == ctx.company_id))
    return {row.id: row for row in ctx.conn.execute(query)}


def _disposed_on(ctx, as_of):
    """The disposals that stood on `as_of`, by asset: dated by then and not reversed by then."""
    query = select(disposal.c.asset_id, disposal.c.disposal_date).where(
        disposal.c.company_id == ctx.company_id, disposal.c.disposal_date <= as_of,
        or_(disposal.c.reversal_date.is_(None), disposal.c.reversal_date > as_of))
    return {row.asset_id: row.disposal_date for row in ctx.conn.execute(query)}


def _credited_elsewhere(ctx, as_of, counts_on):
    """The assets whose disposal standing on `as_of` took the cost off an account that does not count on the same one
    as the asset's cost account: a move and a merge can leave the cost counted elsewhere."""
    entry = m.ledger_entry
    query = (select(asset.c.id, asset.c.cost_account_id, entry.c.account_id, entry.c.functional_credit)
             .join(disposal, and_(disposal.c.asset_id == asset.c.id, disposal.c.company_id == asset.c.company_id))
             .join(entry, and_(entry.c.posting_id == disposal.c.posting_id,
                               entry.c.company_id == disposal.c.company_id))
             .where(asset.c.company_id == ctx.company_id, disposal.c.disposal_date <= as_of,
                    or_(disposal.c.reversal_date.is_(None), disposal.c.reversal_date > as_of)))
    seen, at_home = set(), set()
    for row in ctx.conn.execute(query):
        seen.add(row.id)
        if counts_on(row.account_id) == counts_on(row.cost_account_id) and row.functional_credit > 0:
            at_home.add(row.id)
    return seen - at_home


def _counted(moved, credited, counts_on):
    """The figures of `_moved` with each account's put on the account that counts it."""
    figures: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    for (asset_id, account_id), amount in moved.items():
        figures[asset_id, counts_on(account_id)] += amount
    return figures, {asset_id: set(map(counts_on, ids)) for asset_id, ids in credited.items()}


def _holders(assets, as_of, gone, standing):
    """The one asset holding each cost line on `as_of`, by cost line. Of the assets registered from a line and not
    removed by then, one whose disposal stood holds it first, then one with standing depreciation. With no such
    difference a removed asset holds its line until the day it was removed, and the asset registered from that line
    afterwards holds it from then on."""
    def rank(row):
        return (row["id"] not in gone, row["id"] not in standing, row["removed_on"] or date.max, row["number"])

    holders = {}
    for row in sorted(assets, key=rank):
        if row["removed_on"] is None or row["removed_on"] > as_of:
            holders.setdefault((row["source_posting_id"], row["ledger_line"]), row)
    return holders


def build_register(ctx: Ctx, inp) -> Result:
    as_of = _as_of(ctx, inp)
    cats = {r["id"]: r for r in ctx.conn.execute(select(category).where(
        category.c.company_id == ctx.company_id)).mappings()}
    gone = _disposed_on(ctx, as_of)
    costs = _costs(ctx, as_of)
    depreciated, depreciation_credits = _moved(ctx, line, as_of)
    disposed, disposal_credits = _moved(ctx, disposal, as_of)
    rows, words = [], []
    sh = Shown(ctx.currency)
    standing_cost: dict[str, Decimal] = defaultdict(Decimal)
    standing_accum: dict[str, Decimal] = defaultdict(Decimal)
    shown_accounts: set[str] = set()
    query = select(asset).where(asset.c.company_id == ctx.company_id).order_by(asset.c.number)
    cost_accounts: set[str] = set()
    accum_accounts: set[str] = set()
    assets = ctx.conn.execute(query).mappings().all()
    standing = {key[0] for key, amount in (*depreciated.items(), *disposed.items()) if amount}
    holders = _holders(assets, as_of, gone, standing)
    # an account merged into another counts on that one, as in the trial balance
    counts_on = cache(lambda account_id: counting_account(ctx, account_id)["id"])
    elsewhere_credited = _credited_elsewhere(ctx, as_of, counts_on)
    depreciated, depreciation_credits = _counted(depreciated, depreciation_credits, counts_on)
    disposed, _ = _counted(disposed, disposal_credits, counts_on)
    for row in assets:
        removed = row["removed_on"] is not None and row["removed_on"] <= as_of
        holder = holders.get((row["source_posting_id"], row["ledger_line"]))
        holds = holder is not None and holder["id"] == row["id"]
        # registered from a line another asset held on this date, with nothing of its own in the books then
        if not removed and not holds and row["id"] not in standing:
            continue
        cat = cats[row["category_id"]]
        cost = Decimal(row["cost"])
        cost_account = counts_on(row["cost_account_id"])
        # The accounts its months were posted to, which the category may no longer name.
        accumulated_in = depreciation_credits.get(row["id"], set()) | {counts_on(cat["accumulated_account_id"])}
        accumulated = -sum((depreciated.get((row["id"], a), Decimal(0)) for a in accumulated_in), Decimal(0))
        disposal_date = gone.get(row["id"])
        status = "removed" if removed else "disposed" if disposal_date else "registered"
        booked = costs[row["id"]]
        in_books = booked.posted_on <= as_of and booked.reversed_on is None
        held = cost if holds and in_books else Decimal(0)
        # Another asset holds the cost, and this one's own depreciation stands: only that is left to show.
        elsewhere = status == "registered" and not holds
        if elsewhere:
            cost = Decimal(0)
        book = held - accumulated if elsewhere or (held and status == "registered") else Decimal(0)
        data = dict(asset=row["number"], name=row["name"], category=cat["name"],
                    cost=canonical(cost, ctx.currency), accumulated=canonical(accumulated, ctx.currency),
                    book_value=canonical(book, ctx.currency), status=status,
                    disposal_date=disposal_date.isoformat() if disposal_date else None,
                    cost_in_books=in_books, cost_posted_on=booked.posted_on.isoformat(),
                    cost_reversed_on=booked.reversed_on.isoformat() if booked.reversed_on else None)
        rows.append(data)
        shown_cost = sh.amount(data["cost"], "row", f"{row['number']} cost")
        shown_accum = sh.amount(data["accumulated"], "row", f"{row['number']} accumulated depreciation")
        shown_book = sh.amount(data["book_value"], "row", f"{row['number']} book value")
        why = ""
        if not in_books and not removed:  # a removed asset has no claim on the cost left to explain
            event = (f"was reversed on {booked.reversed_on}" if booked.reversed_on
                     else f"is posted on {booked.posted_on}")
            why = f" Its cost is not in the books on this date: {row['source_document']} {event}."
        elif elsewhere:
            why = f" Its cost is counted at {holder['number']} on this date."
        words.append(f"{row['number']} {row['name']} ({cat['name']}, {status}): "
                     f"cost {shown_cost}, accumulated depreciation {shown_accum}, "
                     f"book value {shown_book} {ctx.currency}.{why}")
        shown_accounts |= accumulated_in | {cost_account}
        cost_accounts.add(cost_account)
        accum_accounts |= accumulated_in
        if not removed:
            standing_cost[cost_account] += held + disposed.get((row["id"], cost_account), Decimal(0))
            if row["id"] in elsewhere_credited:
                standing_cost[cost_account] -= Decimal(row["cost"])
        for account_id in accumulated_in:
            key = (row["id"], account_id)
            standing_accum[account_id] -= depreciated.get(key, Decimal(0)) + disposed.get(key, Decimal(0))
    accounts = []
    for account_id in sorted(shown_accounts):
        account = ctx.conn.execute(select(m.account).where(m.account.c.company_id == ctx.company_id,
                                   m.account.c.id == account_id)).mappings().one()
        cost_total = standing_cost.get(account_id, Decimal(0))
        accum_total = standing_accum.get(account_id, Decimal(0))
        balance = counted_balance(ctx, account_id, as_of)
        accounts.append(dict(number=account["number"], name=account["name"],
                             cost=canonical(cost_total, ctx.currency),
                             ledger_cost=canonical(balance if account_id in cost_accounts else Decimal(0),
                                                 ctx.currency),
                             accumulated=canonical(accum_total, ctx.currency),
                             ledger_accumulated=canonical(-balance if account_id in accum_accounts else Decimal(0),
                                                          ctx.currency)))
        words.append(f"Account {account['number']} {account['name']}: cost "
                     f"{sh.amount(accounts[-1]['cost'], 'row', f"{account['number']} cost")}"
                     f" {ctx.currency}, accumulated depreciation "
                     f"{sh.amount(accounts[-1]['accumulated'], 'row', f"{account['number']} accumulated")}"
                     f" {ctx.currency}.")
    words.append(NOTE)
    data = {"report": "asset_register", "currency": ctx.currency, "as_of": as_of.isoformat(),
            "assets": rows, "accounts": accounts, "note": NOTE}
    return Result("\n".join(words), data, amounts=sh.amounts)


def build_forecast(ctx: Ctx, inp) -> Result:
    start, end = _bounds(ctx, inp)
    query = (select(line.c.date, line.c.amount).join(asset, line.c.asset_id == asset.c.id)
             .where(asset.c.company_id == ctx.company_id, asset.c.status == "registered",
                    line.c.status == "planned", line.c.frozen.is_(False), HAS_AMOUNT))
    if start is not None:
        query = query.where(line.c.date >= start)
    if end is not None:
        query = query.where(line.c.date <= end)
    grouped: dict[str, list] = {}
    for row in ctx.conn.execute(query.order_by(line.c.date)).mappings():
        month = row["date"].isoformat()[:7]
        entry = grouped.setdefault(month, [Decimal(0), 0])
        entry[0] += Decimal(row["amount"])
        entry[1] += 1
    sh = Shown(ctx.currency)
    rows, words = [], []
    for month in sorted(grouped):
        amount, count = grouped[month]
        rows.append(dict(month=month, amount=canonical(amount, ctx.currency), count=count))
        words.append(f"{month}: {sh.amount(rows[-1]['amount'], 'row', month)} {ctx.currency} over {count} line"
                     f"{'' if count == 1 else 's'}.")
    if not rows:
        words.append("No depreciation is planned.")
    data = {"report": "asset_forecast", "currency": ctx.currency,
            "from": start.isoformat() if start else None, "to": end.isoformat() if end else None,
            "rows": rows}
    return Result("\n".join(words), data, amounts=sh.amounts)


ASSET_REGISTER = Report("asset_register", "Asset register", build_register)
ASSET_FORECAST = Report("asset_forecast", "Asset forecast", build_forecast)

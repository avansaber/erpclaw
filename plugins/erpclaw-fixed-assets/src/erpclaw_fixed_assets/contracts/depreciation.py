"""Build monthly schedules and approve each dated voucher or its mirror."""
from datetime import date, timedelta
from decimal import Decimal

from pydantic import Field
from sqlalchemy import and_, select

from erpclaw_core import ledger, models as m
from erpclaw_core.common import Refusal, new_id
from erpclaw_core.contracts import ApprovalNeeds, Contract, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.dialect import rows_summed_by
from erpclaw_core.money import canonical
from erpclaw_core.outcomes import committed_result
from erpclaw_core.plugins import call_service
from erpclaw_core.previews import show_budget_rows

from ..schedule import (HAS_AMOUNT, disposed_refusal, history, history_text, label, line_label, lines_of,
                        monthly_schedule, scheduled_day)
from ..tables import asset, category, schedule_line as line
from .asset import AssetNumber, find_asset, reversed_source
from .category import APP, by_id, check_account, write

VOUCHER = "asset_depreciation"


class Selection(Input):
    asset: str | None = Field(default=None, description="One asset number, or omit for all assets.")


class Post(Selection):
    through: date = Field(description="Include planned months ending on or before this date.")


class Reverse(AssetNumber):
    month: str = Field(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$", description="Month of the posted line, YYYY-MM.")
    reversal_date: date | None = Field(default=None, description=(
        "Date of the reversal. Defaults to the day of the posted line when its period is open, else today."))


def selected(ctx, number):
    if number:
        return [find_asset(ctx, number, registered=True)]
    return ctx.conn.execute(select(asset).where(asset.c.company_id == ctx.company_id,
                            asset.c.status == "registered").order_by(asset.c.number)).mappings().all()


def source_reads(ctx, row, *, skip_reversed=False):
    posting = by_id(ctx, m.posting, row["source_posting_id"])
    if reversed_source(ctx, posting):
        if skip_reversed:
            return []
        raise Refusal(f"{row['source_document']} is reversed, so it cannot be an asset's cost.", "fa_source_reversed")
    return [(asset.name, row["id"]), (category.name, row["category_id"]), ("posting", posting["id"]),
            ("posting_chain_head", ctx.company_id)]


def at_line(number, day, exc):
    """The same refusal, naming the asset and month it stopped at."""
    return Refusal(f"{label(number, day)}: {exc.message}", exc.code, exc.options, exc.capability, **exc.data)


def schedule_plan(ctx, inp):
    batches, reads = [], []
    for row in selected(ctx, inp.asset):
        if row["status"] == "disposed":
            if inp.asset:
                raise disposed_refusal(ctx, row)
            continue
        existing = lines_of(ctx, row["id"])
        reads.append((asset.name, row["id"]))
        reads.extend((line.name, r["id"]) for r in existing)
        if any(r["status"] in ("planned", "posted") for r in existing):
            if inp.asset:
                raise Refusal(f"Asset {row['number']} already has a schedule.", "fa_has_schedule")
            continue
        reads.extend(source_reads(ctx, row))
        batches.append((row, list(monthly_schedule(row, ctx.currency))))
    if not batches:
        raise Refusal("There is no asset to schedule.", "fa_nothing_to_schedule")
    return batches, reads


def preview_schedule(ctx, inp):
    batches, _ = schedule_plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Make depreciation schedules")
    for row, months in batches:
        total = sum(Decimal(r["amount"]) for r in months)
        sh.line(row["number"], f"{row['name']}, {row['method'].replace('_', ' ')}, "
                f"{sh.quantity(len(months))} months from {months[0]['date']} to {months[-1]['date']}, "
                f"total {sh.amount(total)} {ctx.currency}")
    sh.book("Nothing is posted.")
    return Preview(sh.card(), state_token([(r["id"], months) for r, months in batches]))


def commit_schedule(ctx, inp, key):
    batches, _ = schedule_plan(ctx, inp)
    count = 0
    for row, months in batches:
        ctx.conn.execute(line.insert(), [dict(id=new_id(), company_id=ctx.company_id, asset_id=row["id"],
                                             status="planned", **month) for month in months])
        count += len(months)
    return Result(f"Scheduled {count} monthly depreciation lines.", {"count": count})


def posting_plan(ctx, inp):
    batch, reads, skipped = [], [], []
    if not inp.asset:
        for row in ctx.conn.execute(select(asset).where(asset.c.company_id == ctx.company_id,
                                asset.c.status == "disposed").order_by(asset.c.number)).mappings():
            skipped.append(row["number"])
            reads.append((asset.name, row["id"]))
    for row in selected(ctx, inp.asset):
        if row["status"] == "disposed":
            raise disposed_refusal(ctx, row)
        due = ctx.conn.execute(select(line).where(line.c.company_id == ctx.company_id, line.c.asset_id == row["id"],
            line.c.status == "planned", line.c.frozen.is_(False), line.c.date <= inp.through,
            HAS_AMOUNT).order_by(line.c.date)).mappings().all()
        if not due and not inp.asset:
            continue
        standing = source_reads(ctx, row, skip_reversed=not inp.asset)
        if not standing:
            continue
        reads.extend(standing)
        if not due:
            continue
        cat = by_id(ctx, category, row["category_id"])
        for field in ("depreciation_account", "accumulated_account"):
            account = by_id(ctx, m.account, cat[field + "_id"])
            try:
                check_account(field, account)
            except Refusal as exc:
                raise at_line(row["number"], due[0]["date"], exc) from exc
            reads.append(("account", account["id"]))
        reads.extend(tag_reads(ctx, row))
        for month in due:
            amount = Decimal(month["amount"])
            tags = {"Asset": row["number"]}
            entries = [ledger.Line(cat["depreciation_account_id"], debit=amount, dimensions=tags),
                       ledger.Line(cat["accumulated_account_id"], credit=amount, dimensions=tags)]
            try:
                ledger.check_post(ctx, month["date"], VOUCHER, month["id"], entries)
            except Refusal as exc:
                raise at_line(row["number"], month["date"], exc) from exc
            period = ledger.open_period(ctx, month["date"])
            reads.extend([(line.name, month["id"]), ("fiscal_period", period["id"])])
            batch.append((row["number"], month, entries))
    if not batch:
        words = f"No depreciation is due up to {inp.through}."
        if skipped:
            words += f" Skipped disposed assets: {', '.join(skipped)}."
        raise Refusal(words, "fa_nothing_due")
    return batch, reads, skipped


def tag_reads(ctx, row):
    tag = by_id(ctx, m.dimension_value, row["tag_value_id"])
    return [("dimension_value", tag["id"]), ("dimension_type", tag["type_id"])]


def _budget_preview(ctx, batch):
    lines = [{"account_id": ln.account_id, "date": month["date"].isoformat(),
              "debit": str(ln.debit), "credit": str(ln.credit), "dimensions": ln.dimensions}
             for _, month, entries in batch for ln in entries]
    try:
        return call_service(ctx, APP, "budgets.spend_left", {"lines": lines, "warn_only": True})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled" or exc.data.get("plugin") != "budgets":
            raise
        return {"rows": [], "read_set": [], "asks": False}


def preview_post(ctx, inp):
    batch, _, skipped = posting_plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Post depreciation")
    for number in skipped:
        sh.line("Skipped", f"{number} was disposed of.")
    total = Decimal(0)
    lines = {}
    for number, month, entries in batch:
        total += entries[0].debit
        rows = lines.setdefault(month["asset_id"], lines_of(ctx, month["asset_id"]))
        stands = scheduled_day(rows, month)
        moved = "" if stands == month["date"] else f", due on {month['date']}"
        sh.line(label(number, stands), f"{sh.amount(entries[0].debit)} {ctx.currency}{moved}")
        for entry in entries:
            account = by_id(ctx, m.account, entry.account_id)
            side = "debit" if entry.debit else "credit"
            sh.book(f"{month['date']} {account['number']} {account['name']}: {side} {sh.amount(entries[0].debit)}")
    sh.line("Total", f"{sh.amount(total)} {ctx.currency}")
    budget = _budget_preview(ctx, batch)
    show_budget_rows(sh, budget["rows"])
    return Preview(sh.card(), state_token(inp.through, [r["id"] for _, r, _ in batch]),
                   needs=ApprovalNeeds(amount=total), policy_class="ask" if budget["asks"] else None)


def post_read_set(ctx, inp):
    batch, reads, _ = posting_plan(ctx, inp)
    return [*reads, *map(tuple, _budget_preview(ctx, batch)["read_set"])]


def commit_post(ctx, inp, key):
    batch, _, skipped = posting_plan(ctx, inp)
    total = Decimal(0)
    posting_ids = []
    for _, month, entries in batch:
        posted = ledger.post(ctx, month["date"], VOUCHER, month["id"], entries)
        posting_ids.append(posted.posting_id)
        ctx.conn.execute(line.update().where(line.c.company_id == ctx.company_id, line.c.id == month["id"])
                         .values(status="posted", posting_id=posted.posting_id))
        total += entries[0].debit
    document = f"Depreciation through {inp.through.isoformat()}"
    if inp.asset:
        document += f" for {inp.asset}"
    try:
        call_service(ctx, APP, "budgets.check_spend", {
            "posting_ids": posting_ids, "operation_key": key, "document": document, "warn_only": True})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled" or exc.data.get("plugin") != "budgets":
            raise
    sh = Shown(ctx.currency)
    text = f"Posted depreciation of {sh.amount(total, 'total')} {ctx.currency}."
    if skipped:
        text += f" Skipped disposed assets: {', '.join(skipped)}."
    return Result(text, {"total": canonical(total, ctx.currency), "count": len(batch), "skipped": skipped},
                  amounts=sh.amounts)


def period_status(ctx, day):
    """open, locked or closed; None when the books have no period for that day."""
    try:
        return ledger.find_period(ctx, day)["status"]
    except Refusal:
        return None


def shut_words(day, status):
    if status is None:
        return f"there is no accounting period for {day}"
    return f"the period containing {day} is {status}"


def reversal_plan(ctx, inp):
    """The line to reverse, the day of the reversal and the day its replacement is due. With no date sent the
    reversal takes the day of the line while its period is open, so both stay in its year; else today. When the
    line's period is not open, or the reversal falls in another fiscal year than the line, the replacement takes the
    day of the reversal, so that the reversal and the replacement fall in one year."""
    row = find_asset(ctx, inp.asset, registered=True)
    months = lines_of(ctx, row["id"])
    month = next((r for r in months if r["status"] == "posted"
                  and scheduled_day(months, r).isoformat()[:7] == inp.month), None)
    if month is None:
        raise Refusal(f"That line of asset {row['number']} is not posted.", "fa_line_not_posted")
    status = period_status(ctx, month["date"])
    own = status == "open"
    when = inp.reversal_date or (month["date"] if own else ctx.today)
    entries = ledger.check_reverse(ctx, month["posting_id"], when)
    period = ledger.open_period(ctx, when)
    other_year = own and period["fiscal_year_id"] != ledger.find_period(ctx, month["date"])["fiscal_year_id"]
    due = month["date"] if own and not other_year else when
    if due != month["date"]:
        held = {r["date"]: r for r in months if r["status"] in ("planned", "posted")}
        if due in held:
            words = (f"{row['number']} already has a depreciation line due on {due} "
                     f"({line_label(row['number'], months, held[due])}). Give another reversal date")
            day = due - timedelta(days=1)
            while day >= month["date"] and day > due - timedelta(days=62):
                if day not in held and period_status(ctx, day) == "open":
                    words += f", such as {day}"
                    break
                day -= timedelta(days=1)
            raise Refusal(words + ".", "fa_line_day_taken", field="reversal_date")
    reads = [(asset.name, row["id"]), (line.name, month["id"]), ("posting", month["posting_id"]),
             ("posting_chain_head", ctx.company_id), ("fiscal_period", period["id"]), *tag_reads(ctx, row)]
    reads.extend(("account", entry.account_id) for entry in entries)
    return dict(row=row, month=month, months=months, when=when, due=due, status=status, other_year=other_year,
                entries=entries,
                reads=reads)


def preview_reverse(ctx, inp):
    plan = reversal_plan(ctx, inp)
    row, month, when, due = plan["row"], plan["month"], plan["when"], plan["due"]
    sh = Shown(ctx.currency)
    sh.title("Reverse depreciation")
    sh.line("Asset", line_label(row["number"], plan["months"], month))
    sh.line("Reversal date", when.isoformat())
    if inp.reversal_date is None:
        iso = when.isoformat()
        if plan["status"] == "open":
            sh.filled("reversal_date", iso, "line_day",
                      f"{iso}: you did not send reversal_date, so the reversal takes the day of the line it takes back.")
        else:
            sh.filled("reversal_date", iso, "today", f"{iso}: you did not send reversal_date, and "
                      f"{shut_words(month['date'], plan['status'])}, so today is used.")
    sh.line("Amount", f"{sh.amount(month['amount'])} {ctx.currency}")
    for entry in plan["entries"]:
        account = by_id(ctx, m.account, entry.account_id)
        side = "debit" if entry.debit else "credit"
        sh.book(f"{account['number']} {account['name']}: {side} {sh.amount(month['amount'])}")
    if due == month["date"]:
        sh.line("Schedule", f"A replacement line will be due on {due}.")
    else:
        why = (f"the reversal date {when} is in another fiscal year than {month['date']}" if plan["other_year"]
               else shut_words(month["date"], plan["status"]))
        sh.line("Schedule", f"{why[0].upper()}{why[1:]}, so the replacement line will be due on {due}, the day of "
                "the reversal: both fall in the same year.")
    return Preview(sh.card(), state_token(month["id"], when, due),
                   needs=ApprovalNeeds(amount=Decimal(month["amount"])))


def commit_reverse(ctx, inp, key):
    plan = reversal_plan(ctx, inp)
    row, month, when, due = plan["row"], plan["month"], plan["when"], plan["due"]
    reversal = ledger.reverse(ctx, month["posting_id"], when)
    ctx.conn.execute(line.update().where(line.c.company_id == ctx.company_id, line.c.id == month["id"])
                     .values(status="reversed", reversal_posting_id=reversal.posting_id))
    ctx.conn.execute(line.insert().values(id=new_id(), company_id=ctx.company_id, asset_id=row["id"],
                     line_no=month["line_no"], date=due, amount=month["amount"], status="planned",
                     replaces_id=month["id"]))
    sh = Shown(ctx.currency)
    text = (f"Reversed {line_label(row['number'], plan['months'], month)} for {sh.amount(month['amount'], 'amount')} "
            f"{ctx.currency}.")
    if due != month["date"]:
        text += f" The replacement line is due on {due}."
    return Result(text, {"asset": row["number"], "amount": month["amount"]}, amounts=sh.amounts)


def list_depreciation(ctx, inp):
    sh = Shown(ctx.currency)
    if inp.asset:
        row = find_asset(ctx, inp.asset)
        data = history(ctx, row)
        return Result(history_text(sh, row["number"], data), data, amounts=sh.amounts)
    rows, words = [], []
    query = (select(asset.c.number, asset.c.name, asset.c.cost)
             .outerjoin(line, and_(line.c.asset_id == asset.c.id, line.c.status == "posted"))
             .where(asset.c.company_id == ctx.company_id).order_by(asset.c.number))
    for row in rows_summed_by(ctx, query, asset.c.id, line.c.amount, "posted"):
        value = canonical(Decimal(row.cost) - (row.posted or 0), ctx.currency)
        rows.append(dict(asset=row.number, book_value=value))
        words.append(f"{row.number} {row.name}: {sh.amount(value, 'book_value', row.number)} {ctx.currency}.")
    return Result("\n".join(words) or "There are no assets.", {"assets": rows}, amounts=sh.amounts)


CONTRACTS = [
    write("make_depreciation_schedule", "Schedule monthly depreciation for one asset or every unscheduled asset.",
          Selection, preview_schedule, lambda ctx, inp: schedule_plan(ctx, inp)[1], commit_schedule),
    WriteContract("post_depreciation", APP, "write", "Post planned depreciation through a date.", Post,
        preview=preview_post, commit=commit_post, read_set=post_read_set,
        find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract="post_depreciation"),
        moves_money=True, policy_class="routine", amounts=("total",)),
    WriteContract("reverse_depreciation", APP, "write", "Reverse one posted month and plan its replacement.", Reverse,
        preview=preview_reverse, commit=commit_reverse, read_set=lambda ctx, inp: reversal_plan(ctx, inp)["reads"],
        find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract="reverse_depreciation"),
        moves_money=True, policy_class="ask", amounts=("amount",)),
    Contract("list_depreciation", APP, "read", "Show an asset's monthly depreciation or all asset book values.",
             Selection, run=list_depreciation, amounts=("amount", "book_value")),
]

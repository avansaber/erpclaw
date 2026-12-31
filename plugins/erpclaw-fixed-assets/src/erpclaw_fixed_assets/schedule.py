"""Monthly depreciation and the retained history of each schedule."""
from calendar import monthrange
from datetime import date
from decimal import Decimal

from sqlalchemy import Numeric, cast, func, select

from erpclaw_core.common import Refusal
from erpclaw_core.money import canonical, quantize

from .tables import disposal, schedule_line as line


def monthly_schedule(asset, currency):
    cost = Decimal(asset["cost"])
    residual = Decimal(asset["residual"])
    depreciable = cost - residual
    life = asset["life_months"]
    start = asset["in_use_date"]
    book = cost
    for k in range(1, life + 1):
        year, month = divmod(start.year * 12 + start.month - 1 + k - 1, 12)
        month += 1
        if year > date.max.year:
            raise Refusal("The schedule extends beyond the last supported date.", "invalid_field")
        if k == life:
            amount = book - residual
        elif asset["method"] == "straight_line":
            amount = quantize(depreciable * k / life, currency) - (cost - book)
        else:
            amount = min(book - residual, quantize(book * Decimal(asset["yearly_rate"]) / 1200, currency))
        book -= amount
        if amount:  # a month with nothing to depreciate is not planned: the ledger takes no zero line
            yield dict(line_no=k, date=date(year, month, monthrange(year, month)[1]), amount=canonical(amount, currency))


# a planned line kept at zero is never posted, counted as due or counted as voided
HAS_AMOUNT = cast(line.c.amount, Numeric) != 0


def lines_of(ctx, asset_id):
    return ctx.conn.execute(select(line).where(line.c.company_id == ctx.company_id,
        line.c.asset_id == asset_id).order_by(line.c.date, line.c.line_no, line.c.id)).mappings().all()


def editable(ctx, asset):
    rows = lines_of(ctx, asset["id"])
    if any(r["status"] == "posted" for r in rows):
        raise Refusal(f"Asset {asset['number']} has posted depreciation; reverse its posted lines first.",
                      "fa_has_posted")
    return [(line.name, r["id"]) for r in rows]


def planned_months(ctx, asset_id):
    return ctx.conn.scalar(select(func.count()).select_from(line).where(line.c.company_id == ctx.company_id,
        line.c.asset_id == asset_id, line.c.status == "planned", HAS_AMOUNT))


def voided_words(shown, months, again="Make the depreciation schedule again."):
    noun = "month" if months == 1 else "months"
    return f"Voids {shown.quantity(months)} planned {noun}. {again}"


def void_planned(ctx, asset_ids):
    if asset_ids:
        ctx.conn.execute(line.update().where(line.c.company_id == ctx.company_id,
            line.c.asset_id.in_(asset_ids), line.c.status == "planned").values(status="void"))


def label(number, day):
    return f"{number} {day:%b %Y}"


def scheduled_day(rows, row):
    """The month end that a line stands for, from all the lines of its asset. A line that replaces a reversed one
    stands for the same month, also when it is due on the day of that reversal because that month was not open."""
    by_id = {r["id"]: r for r in rows}
    while row["replaces_id"] in by_id:
        row = by_id[row["replaces_id"]]
    return row["date"]


def line_label(number, rows, row):
    return label(number, scheduled_day(rows, row))


def active_disposal(ctx, asset_id):
    return ctx.conn.execute(select(disposal).where(disposal.c.company_id == ctx.company_id,
        disposal.c.asset_id == asset_id, disposal.c.status == "active")).mappings().first()


def disposed_refusal(ctx, row):
    gone = active_disposal(ctx, row["id"])
    when = gone["disposal_date"].isoformat() if gone else "an earlier date"
    return Refusal(f"{row['number']} was disposed of on {when}.", "asset_disposed")


def history(ctx, asset):
    book = Decimal(asset["cost"])
    rows = []
    lines = lines_of(ctx, asset["id"])
    for row in lines:
        data = {key: row[key] for key in ("id", "line_no", "amount", "status", "posting_id",
                                           "reversal_posting_id", "replaces_id", "frozen")}
        data.update(date=row["date"].isoformat(),
                    label=line_label(asset["number"], lines, row) if row["posting_id"] else None)
        if row["status"] == "posted":
            book -= Decimal(row["amount"])
            data["book_value"] = canonical(book, ctx.currency)
        rows.append(data)
    return dict(book_value=canonical(book, ctx.currency), schedule=rows)


def history_text(shown, number, data):
    parts = [f"{number} book value: {shown.amount(data['book_value'], 'book_value', number)} {shown.currency}."]
    for row in data["schedule"]:
        amount = shown.amount(row["amount"], "amount", number)
        entry = f"{row['date']} {amount} {shown.currency}, {row['status']}"
        if row["label"]:
            entry += f", {row['label']}"
        if "book_value" in row:
            entry += f", book value {shown.amount(row['book_value'], 'book_value', number)}"
        parts.append(entry + ".")
    return "\n".join(parts)

"""The reads other apps ask before they undo a document that the asset register counts, and the app's own reads."""
from datetime import date
from decimal import Decimal

from sqlalchemy import and_, func, or_, select

from erpclaw_core import accounts, ledger, models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.document_numbers import posting_of_number
from erpclaw_core.plugins import call_service
from erpclaw_core.voucher_numbers import VoucherNumbersIn, VoucherNumbersOut

from .schedule import HAS_AMOUNT, label
from .tables import asset, disposal, schedule_line as line


class BillIn(ServiceModel):
    bill: str


class AssetNumbers(ServiceModel):
    numbers: list[str]
    disposed: list[str]


def assets_of_bill(ctx: Ctx, inp: BillIn) -> dict:
    posting = posting_of_number(ctx, "fixed_assets", inp.bill)
    rows = []
    if posting and posting["voucher_type"] == "supplier_bill":
        # A disposed asset still holds its bill: the disposal cleared that cost, and can be reversed.
        rows = ctx.conn.execute(select(asset.c.number, asset.c.status).where(
            asset.c.company_id == ctx.company_id, asset.c.source_posting_id == posting["id"],
            asset.c.status.in_(("registered", "disposed"))).order_by(asset.c.number)).all()
    return {"numbers": [row.number for row in rows],
            "disposed": [row.number for row in rows if row.status == "disposed"]}


SERVICE = Service("assets_of_bill", "read", BillIn, AssetNumbers, assets_of_bill)


class PostingIn(ServiceModel):
    posting_id: str
    line: int | None = None


class CountedLine(ServiceModel):
    asset: str
    line: int


class PostingDisposals(ServiceModel):
    proceeds: list[str]
    cost: list[str]
    lines: list[CountedLine]  # the lines of this posting that a disposal counts as proceeds, each with its asset


MOVED_LINE = 2  # the line of a move journal that holds the moved amount


def line_chain(ctx: Ctx, posting_id: str, line_no: int) -> list[tuple[str, int]]:
    """Every ledger line that has held the amount of this one by moves, first to last, the line itself included. Only
    the line itself when the transactions app is off in these books."""
    try:
        found = call_service(ctx, "fixed_assets", "transactions.line_chain",
                             {"posting_id": posting_id, "line": line_no})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled" or exc.data.get("plugin") != "transactions":
            raise
        return [(posting_id, line_no)]
    return [(held["posting_id"], held["line"]) for held in found["lines"]]


def counts_line(posting_id: str, line_no: int) -> tuple:
    """The conditions on a disposal that counts the ledger line: as its proceeds, and as the cost of its asset."""
    return (and_(disposal.c.proceeds_posting_id == posting_id, disposal.c.proceeds_line == line_no),
            and_(asset.c.source_posting_id == posting_id, asset.c.ledger_line == line_no))


def counts_posting(ctx: Ctx, posting_id: str) -> tuple:
    """The conditions on a disposal that counts the posting: any line of it, or, when it is a move journal, any line
    that held the moved amount before it. As the proceeds, and as the cost."""
    chain = line_chain(ctx, posting_id, MOVED_LINE)
    before = [counts_line(*held) for held in chain[:chain.index((posting_id, MOVED_LINE))]]
    return (or_(disposal.c.proceeds_posting_id == posting_id, *(proceeds for proceeds, _ in before)),
            or_(asset.c.source_posting_id == posting_id, *(cost for _, cost in before)))


def standing_disposals(ctx: Ctx, *conditions):
    """The standing disposals that match one of the conditions, each with its asset number."""
    return ctx.conn.execute(select(disposal, asset.c.number.label("asset_number")).join(
        asset, disposal.c.asset_id == asset.c.id).where(disposal.c.company_id == ctx.company_id,
        asset.c.company_id == ctx.company_id, disposal.c.status == "active", or_(*conditions))
        .order_by(asset.c.number)).mappings().all()


def disposals_of_posting(ctx: Ctx, inp: PostingIn) -> dict:
    """The assets whose standing disposal counts a line of the posting as the proceeds of the sale, and those
    whose cost the posting is. A move journal is counted through every line that held the amount before it: undoing it
    would take the amount off the account where the disposal counted it. With a line, only the assets that count that
    ledger line itself: the caller follows the moves of a line."""
    proceeds, cost = (counts_posting(ctx, inp.posting_id) if inp.line is None
                      else counts_line(inp.posting_id, inp.line))
    counted = standing_disposals(ctx, proceeds)
    return {"proceeds": [gone["asset_number"] for gone in counted],
            "cost": [gone["asset_number"] for gone in standing_disposals(ctx, cost)],
            "lines": [{"asset": gone["asset_number"], "line": gone["proceeds_line"]}
                      for gone in counted if gone["proceeds_posting_id"] == inp.posting_id]}


def counting_account(ctx: Ctx, account_id: str) -> dict:
    """The account that counts the entries of this one: itself, or where its merges led."""
    while True:
        account = ctx.conn.execute(select(m.account).where(
            m.account.c.company_id == ctx.company_id, m.account.c.id == account_id)).mappings().one()
        if account["merged_into_id"] is None:
            return dict(account)
        account_id = account["merged_into_id"]


def counted_balance(ctx: Ctx, account_id: str, as_of: date) -> Decimal:
    """The ledger balance of the account together with the accounts merged into it, as the trial balance counts it."""
    return sum((ledger.balance(ctx, each, as_of) for each in accounts.merged_ids(ctx, account_id)), Decimal(0))


class DueDate(ServiceModel):
    date: date


class DueLine(ServiceModel):
    asset: str
    date: date
    amount: str


class DueLines(ServiceModel):
    lines: list[DueLine]


class DueWorkOut(ServiceModel):
    count: int
    summary: str


def due_query(ctx, cutoff):
    return select(asset.c.number.label("asset"), line.c.date, line.c.amount).join(
        line, line.c.asset_id == asset.c.id).where(asset.c.company_id == ctx.company_id,
        asset.c.status == "registered", line.c.status == "planned", line.c.frozen.is_(False),
        line.c.date <= cutoff, HAS_AMOUNT)


def due_lines(ctx, inp):
    rows = ctx.conn.execute(due_query(ctx, inp.date).order_by(line.c.date, asset.c.number)).mappings()
    return {"lines": [{"asset": row["asset"], "date": row["date"].isoformat(), "amount": row["amount"]} for row in rows]}


def due_work(ctx, inp):
    count = ctx.conn.scalar(select(func.count()).select_from(due_query(ctx, inp.date).subquery()))
    words = "No depreciation is due."
    if count:
        words = "1 depreciation line is due." if count == 1 else f"{count} depreciation lines are due."
    return {"count": count, "summary": words}


def voucher_numbers(ctx, inp):
    ids = [pair.voucher_id for pair in inp.pairs if pair.voucher_type == "asset_depreciation"]
    rows = ctx.conn.execute(select(line.c.id, line.c.date, asset.c.number).join(asset, line.c.asset_id == asset.c.id)
                            .where(line.c.company_id == ctx.company_id, line.c.id.in_(ids))) if ids else []
    numbers = [dict(voucher_type="asset_depreciation", voucher_id=r.id, number=label(r.number, r.date))
               for r in rows]
    gone_ids = [pair.voucher_id for pair in inp.pairs if pair.voucher_type == "asset_disposal"]
    if gone_ids:
        gone = ctx.conn.execute(select(disposal.c.id, disposal.c.disposal_date, asset.c.number)
            .join(asset, disposal.c.asset_id == asset.c.id)
            .where(disposal.c.company_id == ctx.company_id, disposal.c.id.in_(gone_ids))).all()
        numbers.extend(dict(voucher_type="asset_disposal", voucher_id=r.id,
                            number=label(r.number, r.disposal_date)) for r in gone)
    return {"numbers": numbers}


SERVICES = [SERVICE, Service("disposals_of_posting", "read", PostingIn, PostingDisposals, disposals_of_posting),
            Service("due_lines", "read", DueDate, DueLines, due_lines),
            Service("due_work", "read", DueDate, DueWorkOut, due_work),
            Service("voucher_numbers", "read", VoucherNumbersIn, VoucherNumbersOut, voucher_numbers)]

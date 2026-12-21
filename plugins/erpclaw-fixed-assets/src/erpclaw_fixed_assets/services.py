"""The reads other apps ask before they undo a document that the asset register counts, and the app's own reads."""
from datetime import date

from sqlalchemy import func, select

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.document_numbers import posting_of_number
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


class PostingDisposals(ServiceModel):
    proceeds: list[str]
    cost: list[str]


def disposals_of_posting(ctx: Ctx, inp: PostingIn) -> dict:
    """The assets whose standing disposal counts a line of the posting as the proceeds of the sale, and those
    whose cost the posting is."""
    def numbers(condition):
        return list(ctx.conn.execute(select(asset.c.number).join(disposal, disposal.c.asset_id == asset.c.id).where(
            asset.c.company_id == ctx.company_id, disposal.c.company_id == ctx.company_id,
            disposal.c.status == "active", condition).order_by(asset.c.number)).scalars())

    return {"proceeds": numbers(disposal.c.proceeds_posting_id == inp.posting_id),
            "cost": numbers(asset.c.source_posting_id == inp.posting_id)}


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

"""Frozen operation costs, logged totals, and the shares taken into finished goods."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, localcontext

from sqlalchemy import select

from erpclaw_core import ledger, models as m
from erpclaw_core.common import Ctx, new_id
from erpclaw_core.money import fmt_qty, quantize, share_of

from . import tables as t
from .operation_price import operation_cost

ZERO = Decimal(0)


def money(value: Decimal, currency: str) -> str:
    """A money figure as stored: exact text at the books currency's scale."""
    return format(quantize(value, currency), "f")


@dataclass
class Frozen:
    """One operation of an order: as a release would freeze it, or as it froze it."""
    line_no: int
    sequence: int
    operation: str
    work_center_id: str
    work_center: str  # the work center's name as it reads now
    hour_rate: Decimal
    account_id: str
    account: str  # the account's number
    minutes: Decimal
    fixed_time: bool
    planned: Decimal
    mode: str
    absorbed: Decimal = ZERO
    absorbed_units: Decimal = ZERO
    id: str | None = None  # the stored row's id, once frozen
    source: str | None = None  # the revision's operation line it is frozen from, before the release

    @property
    def read_rows(self) -> set[tuple[str, str]]:
        rows = {("mfg_work_center", self.work_center_id), ("account", self.account_id)}
        if self.id is not None:
            rows.add(("mfg_work_order_operation", self.id))
        if self.source is not None:
            rows.add(("mfg_bom_operation_line", self.source))
        return rows


def order_minutes(minutes: str, fixed_time: bool, qty: Decimal) -> Decimal:
    """An operation's minutes for the whole order: once when fixed-time, else one unit's minutes times the quantity,
    exactly."""
    if fixed_time:
        return Decimal(minutes)
    with localcontext() as context:
        context.prec = 60
        return Decimal(minutes) * qty


def to_freeze(ctx: Ctx, order: dict) -> list[Frozen]:
    """What releasing the order would freeze, in the revision's order: each operation at its work center's rate and
    account today. An archived work center still freezes, as the revision that names it is valid."""
    if order["rev_id"] is None:
        return []
    x, wc, a = t.bom_operation_line, t.work_center, m.account
    rows = ctx.conn.execute(
        select(x.c.id, x.c.sequence, x.c.operation, x.c.minutes, x.c.fixed_time, x.c.mode, x.c.work_center_id,
               wc.c.name.label("work_center"), wc.c.hour_rate, wc.c.expense_account_id, a.c.number)
        .join(wc, (wc.c.company_id == x.c.company_id) & (wc.c.id == x.c.work_center_id))
        .join(a, (a.c.company_id == wc.c.company_id) & (a.c.id == wc.c.expense_account_id))
        .where(x.c.company_id == ctx.company_id, x.c.rev_id == order["rev_id"])
        .order_by(x.c.sequence, x.c.line_no)).mappings().all()
    qty = Decimal(order["qty"])
    out = []
    for n, r in enumerate(rows, 1):
        minutes = order_minutes(r["minutes"], r["fixed_time"], qty)
        out.append(Frozen(n, r["sequence"], r["operation"], r["work_center_id"], r["work_center"],
                          Decimal(r["hour_rate"]), r["expense_account_id"], r["number"], minutes, r["fixed_time"],
                          operation_cost(r["hour_rate"], minutes, ctx.currency), r["mode"], source=r["id"]))
    return out


def freeze(ctx: Ctx, order_id: str, operations: list[Frozen]) -> None:
    """Store what the release froze, with nothing absorbed yet."""
    for op in operations:
        op.id = new_id()
        ctx.conn.execute(t.work_order_operation.insert().values(
            id=op.id, company_id=ctx.company_id, order_id=order_id, line_no=op.line_no, sequence=op.sequence,
            operation=op.operation, work_center_id=op.work_center_id, hour_rate=money(op.hour_rate, ctx.currency),
            expense_account_id=op.account_id, minutes=fmt_qty(op.minutes), fixed_time=op.fixed_time,
            planned_cost=money(op.planned, ctx.currency), mode=op.mode, absorbed=money(ZERO, ctx.currency),
            absorbed_units="0"))


def frozen(ctx: Ctx, order_id: str) -> list[Frozen]:
    """The order's operations as its release froze them, in order, with what is absorbed so far."""
    x, wc, a = t.work_order_operation, t.work_center, m.account
    rows = ctx.conn.execute(
        select(x, wc.c.name.label("work_center"), a.c.number.label("account"))
        .join(wc, (wc.c.company_id == x.c.company_id) & (wc.c.id == x.c.work_center_id))
        .join(a, (a.c.company_id == x.c.company_id) & (a.c.id == x.c.expense_account_id))
        .where(x.c.company_id == ctx.company_id, x.c.order_id == order_id).order_by(x.c.line_no)).mappings().all()
    return [Frozen(r["line_no"], r["sequence"], r["operation"], r["work_center_id"], r["work_center"],
                   Decimal(r["hour_rate"]), r["expense_account_id"], r["account"], Decimal(r["minutes"]),
                   r["fixed_time"], Decimal(r["planned_cost"]), r["mode"], Decimal(r["absorbed"]),
                   Decimal(r["absorbed_units"]), id=r["id"]) for r in rows]


@dataclass
class Logged:
    minutes: Decimal = ZERO
    good: Decimal = ZERO
    cost: Decimal = ZERO


def time_logs(ctx: Ctx, order_id: str) -> list[dict]:
    """One order's logs in recorded order."""
    x = t.time_log
    return [dict(row) for row in ctx.conn.execute(select(x).where(
        x.c.company_id == ctx.company_id, x.c.order_id == order_id).order_by(x.c.log_no)).mappings()]


def log_totals(rows: list[dict]) -> dict[str, Logged]:
    totals = defaultdict(Logged)
    with localcontext() as context:
        context.prec = 60
        for row in rows:
            total = totals[row["operation_id"]]
            total.minutes += Decimal(row["minutes"])
            total.good += Decimal(row["good"])
            total.cost += Decimal(row["cost"])
    return dict(totals)


@dataclass(frozen=True)
class Share:
    cost: Decimal
    units: Decimal = ZERO


def shares(operations: list[Frozen], logged: dict[str, Logged], good: Decimal, good_so_far: Decimal,
           order_qty: Decimal, currency: str) -> list[Share]:
    """Allocate planned cost by cumulative progress, or actual cost over the remaining logged units."""
    out = []
    for op in operations:
        if op.mode == "actual":
            log = logged.get(op.id, Logged())
            left = log.good - op.absorbed_units
            units = min(good, left)
            remaining = log.cost - op.absorbed
            if not units:
                cost = ZERO
            elif units == left:
                cost = remaining
            else:
                cost = share_of(remaining, units, left, ZERO, currency)
            out.append(Share(cost, units))
        elif good_so_far >= order_qty:
            out.append(Share(op.planned - op.absorbed))
        else:
            out.append(Share(share_of(op.planned, good_so_far, order_qty, op.absorbed, currency)))
    return out


def share_lines(operations: list[Frozen], taken: list[Decimal]) -> list[ledger.Line]:
    """The completion's credit to each operation's frozen account: one line for each share above zero."""
    return [ledger.Line(op.account_id, credit=share) for op, share in zip(operations, taken) if share]


def absorb(ctx: Ctx, operations: list[Frozen], taken: list[Share]) -> None:
    """Advance the absorbed cost and logged units from the values used by the completion."""
    x = t.work_order_operation
    for op, share in zip(operations, taken):
        if not share.cost and not share.units:
            continue
        done = ctx.conn.execute(x.update().where(
            x.c.company_id == ctx.company_id, x.c.id == op.id, x.c.absorbed == money(op.absorbed, ctx.currency),
            x.c.absorbed_units == fmt_qty(op.absorbed_units)
        ).values(absorbed=money(op.absorbed + share.cost, ctx.currency),
                 absorbed_units=fmt_qty(op.absorbed_units + share.units)))
        if done.rowcount != 1:  # the card's read set holds the row, so it cannot have moved under the approval
            raise RuntimeError(f"work order operation {op.id} moved under its completion")


def give_back(ctx: Ctx, order_id: str) -> None:
    """A cancel reversed every completion's share lines: nothing stays absorbed."""
    x = t.work_order_operation
    zero = money(ZERO, ctx.currency)
    ctx.conn.execute(x.update().where(x.c.company_id == ctx.company_id, x.c.order_id == order_id,
                                      (x.c.absorbed != zero) | (x.c.absorbed_units != "0"))
                     .values(absorbed=zero, absorbed_units="0"))

"""The profit measure: sales net of returns and discounts given less the cost of goods sold in a period.

Sales is the net credit on accounts 4100 (Sales), 4120 (Discounts Given) and
4130 (Sales Returns) together and the cost of goods sold
is the net debit on account 5100 (Cost of Goods Sold), both for postings
dated inside the period. A line on an account merged into one of the four
counts on that account (`accounts.merged_ids`). The query follows `receivables`
(`core_contracts.py`): the `ledger_entry` joined to `account` and
`posting`, filtered to this company, read from the books-currency columns
`functional_debit` and `functional_credit`, summed in exact minor units.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from . import models as m
from .accounts import merged_ids
from .common import Ctx
from .ledger import CLOSING
from .metrics import Metric, MetricResult, MetricRow
from .money import MINOR_UNITS
from .periods import Period

BASIS = ("sales net of returns and discounts given (4100, 4120, 4130) "
         "less the cost of goods sold (5100), from the ledger")
SALES = "Sales"
COST = "Cost of goods sold"
TITLE = "Gross profit (sales less the cost of goods sold)"


def run(ctx: Ctx, period: Period, customer: str | None, city: str | None) -> MetricResult:
    le, a, po = m.ledger_entry, m.account, m.posting
    counted: dict[str, str] = {}  # account id -> the number of the account it counts on
    for aid, number in ctx.conn.execute(select(a.c.id, a.c.number).where(
            a.c.company_id == ctx.company_id, a.c.number.in_(["4100", "4120", "4130", "5100"]))).all():
        for source in merged_ids(ctx, aid):
            counted[source] = number
    q = (select(le.c.account_id, le.c.functional_debit, le.c.functional_credit)
         .join(po, po.c.id == le.c.posting_id)
         .where(le.c.company_id == ctx.company_id, le.c.account_id.in_(sorted(counted)),
                po.c.posting_date >= period.start, po.c.posting_date <= period.end,
                po.c.voucher_type != CLOSING))
    rows = ctx.conn.execute(q).all()
    if not rows:
        return MetricResult("profit", TITLE, period, BASIS, None)
    # Sum exact minor units independently of the caller's decimal context.
    places = MINOR_UNITS.get(ctx.currency, 2)

    def minor(value):
        sign, digits, exponent = value.as_tuple()
        integer = int("".join(map(str, digits)) or "0")
        shift = exponent + places
        integer = integer * 10 ** shift if shift >= 0 else integer // 10 ** -shift
        return -integer if sign else integer

    def amount(value):
        return Decimal((int(value < 0), tuple(map(int, str(abs(value)))), -places))

    sales, cost = 0, 0
    for r in rows:
        if counted[r.account_id] == "5100":
            cost += minor(r.functional_debit) - minor(r.functional_credit)
        else:
            sales += minor(r.functional_credit) - minor(r.functional_debit)
    if sales == 0 and cost == 0:
        return MetricResult("profit", TITLE, period, BASIS, None)
    out = [MetricRow(SALES, amount(sales)), MetricRow(COST, amount(cost))]
    return MetricResult("profit", TITLE, period, BASIS, amount(sales - cost), rows=out,
                        row_count=len(rows),
                        method=("net credit on Sales, Sales Returns and Discounts Given "
                                "(4100, 4120, 4130) less net debit on Cost of Goods Sold (5100)"))


PROFIT = Metric("profit", TITLE,
                "gross profit in a period: invoiced sales less the cost of goods sold "
                "(not net profit; net profit is the profit_and_loss report)",
                run, planned=None)

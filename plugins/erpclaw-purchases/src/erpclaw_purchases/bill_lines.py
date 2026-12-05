"""One bill's expense lines for another plugin, through a declared read service.

Stock's landed cost spreads a freight charge over receipts and credits the
bill's freight expense account; it reads the bill through this service, never
the purchases tables. The service finds the bill with the submit path's own
finder and answers the bill's number, state and currency with each expense
line's account and amount. A line tied to an ordered item is a goods line,
never an expense line.
"""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.money import to_decimal

from .submit import bill_lines, find_bill

NAME = "bill_expense_lines"
STATES = ("draft", "submitted", "cancelled")


class BillExpenseLinesIn(ServiceModel):
    bill: str


class BillExpenseLineOut(ServiceModel):
    account: str
    number: str
    name: str
    amount: str


class BillExpenseLinesOut(ServiceModel):
    number: str
    state: str
    currency: str
    lines: list[BillExpenseLineOut]


def bill_expense_lines(ctx: Ctx, inp: BillExpenseLinesIn) -> dict:
    """The named bill's number, state and currency with its expense lines in
    their order on it: each line's account id, number, name and amount. The
    bill of any state answers, so the caller says why a state does not fit."""
    bill = find_bill(ctx, inp.bill, STATES)
    out = []
    for line in bill_lines(ctx, bill["id"]):
        if line.get("item_id") is not None or line.get("order_line_id") is not None:
            continue
        row = ctx.conn.execute(select(m.account).where(
            m.account.c.company_id == ctx.company_id,
            m.account.c.id == line["account_id"])).mappings().one()
        out.append({"account": row["id"], "number": row["number"], "name": row["name"],
                    "amount": format(to_decimal(line["amount"]), "f")})
    return {"number": bill["number"], "state": bill["status"],
            "currency": bill.get("currency") or ctx.currency, "lines": out}


SERVICE = Service(NAME, "read", BillExpenseLinesIn, BillExpenseLinesOut, bill_expense_lines)
SERVICES = [SERVICE]

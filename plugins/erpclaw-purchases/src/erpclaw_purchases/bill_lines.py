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


def account_lines(ctx: Ctx, bill_id: str):
    """Bill line number and account-line position in the original posting."""
    position = 0
    for ordinal, line in enumerate(bill_lines(ctx, bill_id), 1):
        if line["item_id"] is not None or line["order_line_id"] is not None:
            continue
        position += 1
        account = ctx.conn.execute(select(m.account).where(
            m.account.c.company_id == ctx.company_id, m.account.c.id == line["account_id"])).mappings().one()
        yield line["line_no"] or ordinal, position, account, format(to_decimal(line["amount"]), "f")


def _summary(ctx, bill, lines):
    return {"number": bill["number"], "state": bill["status"],
            "currency": bill.get("currency") or ctx.currency, "lines": lines}


def bill_expense_lines(ctx: Ctx, inp: BillExpenseLinesIn) -> dict:
    bill = find_bill(ctx, inp.bill, STATES)
    lines = [{"account": acc["id"], "number": acc["number"], "name": acc["name"], "amount": amount}
             for _, _, acc, amount in account_lines(ctx, bill["id"]) if acc["account_type"] != "fixed_asset"]
    return _summary(ctx, bill, lines)


class BillAssetLine(BillExpenseLineOut):
    line: int
    ledger_line: int | None
    books_amount: str | None


class BillAssetLinesOut(BillExpenseLinesOut):
    lines: list[BillAssetLine]


def bill_asset_lines(ctx: Ctx, inp: BillExpenseLinesIn) -> dict:
    bill = find_bill(ctx, inp.bill, STATES)
    entry, posting = m.ledger_entry, m.posting
    rows = ctx.conn.execute(select(entry.c.line_no, entry.c.account_id, entry.c.functional_debit)
        .join(posting, entry.c.posting_id == posting.c.id).where(
            posting.c.company_id == ctx.company_id, posting.c.voucher_type == "supplier_bill",
            posting.c.voucher_id == bill["id"]))
    debits = {(row.line_no, row.account_id): row.functional_debit for row in rows if row.functional_debit > 0}
    lines = []
    for number, position, account, amount in account_lines(ctx, bill["id"]):
        if account["account_type"] == "fixed_asset":
            debit = debits.get((position, account["id"]))
            lines.append({"line": number, "account": account["id"], "number": account["number"],
                          "name": account["name"], "amount": amount,
                          "ledger_line": position if debit is not None else None,
                          "books_amount": format(debit, "f") if debit is not None else None})
    return _summary(ctx, bill, lines)


SERVICE = Service(NAME, "read", BillExpenseLinesIn, BillExpenseLinesOut, bill_expense_lines)
SERVICES = [SERVICE, Service("bill_asset_lines", "read", BillExpenseLinesIn, BillAssetLinesOut, bill_asset_lines)]

"""One bill's expense lines for another plugin, through a declared read service.

Stock's landed cost spreads a freight charge over receipts and credits the
bill's freight expense account; it reads the bill through this service, never
the purchases tables. The service finds the bill with the submit path's own
finder and answers the bill's number, state and currency with each expense
line's account and amount, and what the line posted in the books currency
(`books_amount`: the debit of its ledger line, without a tax inside the
price; none for a bill not posted). An expense line that was moved to another
account since (`transactions.line_moves`) is named on the account where it is
now. A line tied to an ordered item is a goods line, never an expense line.
A bill that took over a delivery posted none of its lines (the delivery
posted the goods, the bill only its tax), so it gives no expense line.
"""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core import models as m, payables
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.payable_tables import supplier_payable
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.plugins import call_service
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
    books_amount: str | None = None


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


def _books_debits(ctx: Ctx, bill_id: str) -> dict:
    """The functional debit of each ledger line of the bill's posting, by line position and account."""
    entry, posting = m.ledger_entry, m.posting
    rows = ctx.conn.execute(select(entry.c.line_no, entry.c.account_id, entry.c.functional_debit)
        .join(posting, entry.c.posting_id == posting.c.id).where(
            posting.c.company_id == ctx.company_id, posting.c.voucher_type == "supplier_bill",
            posting.c.voucher_id == bill_id))
    return {(row.line_no, row.account_id): row.functional_debit for row in rows if row.functional_debit > 0}


def _posting_id(ctx: Ctx, bill_id: str) -> str | None:
    """The bill's own posting, not a reversal of it; none for a bill not posted."""
    return ctx.conn.execute(select(m.posting.c.id).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == "supplier_bill",
        m.posting.c.voucher_id == bill_id, m.posting.c.reverses_posting_id.is_(None))
        .order_by(m.posting.c.seq)).scalars().first()


def _account_now(ctx: Ctx, posting_id: str, position: int, account: dict) -> dict:
    """The account a ledger line of the bill is on now: the last standing move took it there. As posted when the
    transactions app is off in these books."""
    try:
        moves = call_service(ctx, "purchases", "transactions.line_moves",
                             {"posting_id": posting_id, "line": position})["moves"]
    except Refusal as exc:
        if exc.code != "plugin_not_enabled" or exc.data.get("plugin") != "transactions":
            raise
        return account
    if not moves:
        return account
    return dict(ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.id == moves[-1]["account_id"])).mappings().one())


def _took_over_delivery(ctx: Ctx, bill: dict) -> bool:
    """Whether the bill took over the payable of a delivery: the delivery's item then carries the bill's number."""
    return ctx.conn.execute(select(supplier_payable.c.id).where(
        supplier_payable.c.company_id == ctx.company_id, supplier_payable.c.supplier_id == bill["supplier_id"],
        supplier_payable.c.source_type == payables.DELIVERY,
        supplier_payable.c.source_number == bill["number"]).limit(1)).first() is not None


def taken_receipt(ctx: Ctx, bill: dict) -> str | None:
    """The goods receipt whose payable the bill took over: its number, "" when the stock plugin cannot name it, or
    None when the bill took over no delivery."""
    source_id = ctx.conn.execute(select(supplier_payable.c.source_id).where(
        supplier_payable.c.company_id == ctx.company_id, supplier_payable.c.supplier_id == bill["supplier_id"],
        supplier_payable.c.source_type == payables.DELIVERY,
        supplier_payable.c.source_number == bill["number"]).limit(1)).scalar_one_or_none()
    if source_id is None:
        return None
    try:
        return call_service(ctx, "purchases", "stock.receipt_of_voucher", {"voucher_id": source_id})["number"] or ""
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return ""


def refuse_if_took_over(ctx: Ctx, bill: dict, cannot: str) -> None:
    """The refusal of a step on a bill that took over a delivery: its lines hold the delivery's goods on the stock
    account, so an item put on a line, or a credit of it, would take the goods' value out of the stock account
    while the goods stay in stock. `cannot` says what the bill cannot do."""
    receipt = taken_receipt(ctx, bill)
    if receipt is None:
        return
    named = f"goods receipt {receipt}" if receipt else "a goods receipt"
    raise Refusal(f"{bill['number']} took over {named}, so {cannot}.", "took_over_receipt")


def bill_expense_lines(ctx: Ctx, inp: BillExpenseLinesIn) -> dict:
    bill = find_bill(ctx, inp.bill, STATES)
    if _took_over_delivery(ctx, bill):
        return _summary(ctx, bill, [])
    debits = _books_debits(ctx, bill["id"])
    posting_id = _posting_id(ctx, bill["id"]) if debits else None
    lines = []
    for _, position, posted_on, amount in account_lines(ctx, bill["id"]):
        if posted_on["account_type"] == "fixed_asset":
            continue
        debit = debits.get((position, posted_on["id"]))
        acc = posted_on if debit is None or posting_id is None else _account_now(ctx, posting_id, position, posted_on)
        lines.append({"account": acc["id"], "number": acc["number"], "name": acc["name"], "amount": amount,
                      "books_amount": format(debit, "f") if debit is not None else None})
    return _summary(ctx, bill, lines)


class BillAssetLine(BillExpenseLineOut):
    line: int
    ledger_line: int | None


class BillAssetLinesOut(BillExpenseLinesOut):
    lines: list[BillAssetLine]


def bill_asset_lines(ctx: Ctx, inp: BillExpenseLinesIn) -> dict:
    bill = find_bill(ctx, inp.bill, STATES)
    debits = _books_debits(ctx, bill["id"])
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

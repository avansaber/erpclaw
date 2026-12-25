"""One approved opening posting with bank balances, supplier debts and derived equity."""
from __future__ import annotations

import hashlib
import json
from contextvars import ContextVar
from dataclasses import dataclass
from dataclasses import field as dc_field
from datetime import date
from decimal import Decimal

from pydantic import Field
from sqlalchemy import inspect, select

from . import db, ledger, masters, models as m, payables
from .common import Ctx, Refusal, audit, new_id, now
from .contracts import Amount, ApprovalNeeds, Input, Money, Preview, Result, Service, ServiceModel, Shown, WriteContract
from .makers import card_plugin
from .money import MoneyError, to_amount, to_decimal
from .numbering import next_number
from .payable_tables import supplier_payable
from .previews import PreviewBase
from .textkey import text_key

NAME = "record_opening_position"
EQUITY_NAME = "Opening balance (owner's equity)"

# The roles whose balances never post through the opening balances service: their balances come from the
# open items and the stock file instead. The balances import card reads this list too.
BALANCES_CHECK_ROLES = ("receivable", "payable", "stock", "opening_clearing")
# A second balances file names what it found: the service fills in its voucher number, the import card its own.
BALANCES_ALREADY_IMPORTED_TEXT = "Opening balances came from a file already ({}); correct a balance with a journal."
_CHECK_ROW_SOURCES = {
    "receivable": "the open invoices",
    "payable": "the open bills",
    "stock": "the stock file",
    "opening_clearing": "the open items",
}

# Only commit_opening sets this, after validating its approved input and posting.
# It is execution-local authority for item creation, never request/context data.
_opening_item_commit: ContextVar[Ctx | None] = ContextVar("opening_item_commit", default=None)


def settle_customer_receivable(ctx: Ctx, item: dict, amount: Decimal) -> None:
    """Apply a receipt against the balance read when its payment was planned."""
    outstanding = to_decimal(item["outstanding"])
    if item["status"] != "open" or amount <= 0 or amount > outstanding:
        raise Refusal("That opening balance changed while the payment was being saved; nothing was saved.", "conflict")
    new_out = outstanding - amount
    res = ctx.conn.execute(m.customer_opening_receivable.update().where(
        m.customer_opening_receivable.c.company_id == ctx.company_id,
        m.customer_opening_receivable.c.id == item["id"],
        m.customer_opening_receivable.c.outstanding == item["outstanding"],
        m.customer_opening_receivable.c.status == item["status"]).values(
            outstanding=new_out, status="paid" if new_out == 0 else "open"))
    if res.rowcount != 1:
        raise Refusal("That opening balance changed while the payment was being saved; nothing was saved.", "conflict")


def restore_customer_receivable(ctx: Ctx, item: dict, amount: Decimal) -> None:
    """Restore a payment allocation without exceeding the original balance."""
    outstanding = to_decimal(item["outstanding"])
    if (amount <= 0 or outstanding + amount > to_decimal(item["amount"])
            or item["status"] != ("paid" if outstanding == 0 else "open")):
        raise Refusal("That opening balance changed while the payment was being reversed; nothing was saved.", "conflict")
    out = outstanding + amount
    res = ctx.conn.execute(m.customer_opening_receivable.update().where(
        m.customer_opening_receivable.c.company_id == ctx.company_id,
        m.customer_opening_receivable.c.id == item["id"],
        m.customer_opening_receivable.c.outstanding == item["outstanding"],
        m.customer_opening_receivable.c.status == item["status"]).values(outstanding=out, status="open"))
    if res.rowcount != 1:
        raise Refusal("That opening balance changed while the payment was being reversed; nothing was saved.", "conflict")


class BankLine(Input):
    account: str | None = Field(default=None, min_length=1, max_length=200,
        description="Bank or cash account named by the owner; when missing, the only one is used.")
    amount: str = Field(min_length=1, max_length=80, description="Positive amount as exact decimal text.")


class SupplierLine(Input):
    supplier: str = Field(min_length=1, max_length=200, description="Supplier named by the owner.")
    amount: str = Field(min_length=1, max_length=80, description="Positive debt as exact decimal text.")
    old_reference: str | None = Field(default=None, max_length=200,
        description="The supplier's old bill or statement reference, only if the owner said one.")
    due_date: date | None = Field(default=None, description="Due date as YYYY-MM-DD, only if the owner said one.")


class CustomerLine(Input):
    customer: str = Field(min_length=1, max_length=200, description="Customer named by the owner.")
    amount: str = Field(min_length=1, max_length=80, description="Positive amount owed as exact decimal text.")
    old_reference: str | None = Field(default=None, max_length=200,
        description="The old invoice or statement reference, only if the owner said one.")
    due_date: date | None = Field(default=None, description="Due date as YYYY-MM-DD, only if the owner said one.")


class StockLine(Input):
    item: str = Field(min_length=1, max_length=200, description="Item held at the start, named by the owner.")
    warehouse: str = Field(min_length=1, max_length=140,
        description="Warehouse holding the stock, named by the owner.")
    quantity: str = Field(description="Quantity on hand as exact decimal text.")
    rate: str = Field(description="Cost per unit as exact decimal text.")


class RecordOpeningPosition(Input):
    stock_lines: list[StockLine] = Field(default_factory=list, max_length=20,
        description="Stock on hand at the start, one line per item and warehouse.")
    bank_lines: list[BankLine] = Field(default_factory=list, max_length=5,
        description="Starting bank and cash balances, one line per account.")
    supplier_lines: list[SupplierLine] = Field(default_factory=list, max_length=20,
        description="What suppliers were owed at the start, one line per supplier.")
    customer_lines: list[CustomerLine] = Field(default_factory=list, max_length=20,
        description="What customers owed at the start, one line per customer.")


def _hand_operation_keys(ctx: Ctx) -> set[str]:
    """The operation keys of this company's hand position cards."""
    return set(ctx.conn.execute(select(m.approval.c.operation_key).where(
        m.approval.c.company_id == ctx.company_id, m.approval.c.contract == NAME)).scalars().all())


def _opening_postings(ctx: Ctx) -> list[dict]:
    return [dict(r) for r in ctx.conn.execute(select(m.posting).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == ledger.OPENING)).mappings().all()]


def _hand_posting_ids(ctx: Ctx) -> set[str]:
    keys = _hand_operation_keys(ctx)
    return {p["id"] for p in _opening_postings(ctx) if p["operation_key"] in keys}


def _file_opening_postings(ctx: Ctx) -> list[dict]:
    keys = _hand_operation_keys(ctx)
    return [p for p in _opening_postings(ctx) if p["operation_key"] not in keys]


def _account_ids(ctx: Ctx, role: str) -> list[str]:
    return list(ctx.conn.execute(select(m.account.c.id).where(
        m.account.c.company_id == ctx.company_id, m.account.c.account_type == role)).scalars().all())


def _postings_with_accounts(ctx: Ctx, account_ids: list[str]) -> set[str]:
    if not account_ids:
        return set()
    return set(ctx.conn.execute(select(m.ledger_entry.c.posting_id).where(
        m.ledger_entry.c.company_id == ctx.company_id,
        m.ledger_entry.c.account_id.in_(account_ids))).scalars().all())


def opening_ways(ctx: Ctx) -> dict[str, str]:
    """How each opening side entered: typed by hand or imported from a file.

    Reads core tables and the ledger only, each account by its role. Sides
    with nothing are left out. When both marks exist for customers or
    suppliers the file wins, so a hand card meets the file rule before the
    once rule; for the ledger the hand wins, so a file card meets the hand
    rule first.
    """
    ways: dict[str, str] = {}
    hand_ids = _hand_posting_ids(ctx)
    file_openings = _file_opening_postings(ctx)
    hand_customers = ctx.conn.execute(select(m.customer_opening_receivable.c.id).where(
        m.customer_opening_receivable.c.company_id == ctx.company_id).limit(1)).first() is not None
    clearing = _postings_with_accounts(ctx, _account_ids(ctx, "opening_clearing"))
    receivable = _postings_with_accounts(ctx, _account_ids(ctx, "receivable"))
    if receivable & clearing:
        ways["customers"] = "file"
    elif hand_customers:
        ways["customers"] = "hand"
    hand_suppliers = ctx.conn.execute(select(supplier_payable.c.id).where(
        supplier_payable.c.company_id == ctx.company_id,
        supplier_payable.c.source_type == ledger.OPENING).limit(1)).first() is not None
    payable = _postings_with_accounts(ctx, _account_ids(ctx, "payable"))
    if payable & clearing:
        ways["suppliers"] = "file"
    elif hand_suppliers:
        ways["suppliers"] = "hand"
    hand_ledger = False
    if hand_ids:
        money_ids = _account_ids(ctx, "bank") + _account_ids(ctx, "cash")
        if money_ids:
            hand_ledger = ctx.conn.execute(select(m.ledger_entry.c.posting_id).where(
                m.ledger_entry.c.company_id == ctx.company_id,
                m.ledger_entry.c.posting_id.in_(hand_ids),
                m.ledger_entry.c.account_id.in_(money_ids)).limit(1)).first() is not None
    if hand_ledger:
        ways["ledger"] = "hand"
    elif file_openings:
        ways["ledger"] = "file"
    return ways


def _check_ways(ctx: Ctx, inp: RecordOpeningPosition) -> None:
    """A bank line refuses when the balances came by file. An old invoice or bill typed on the card is always
    let in: it is how one that the files left out comes into the books, also after the sign-off."""
    ways = opening_ways(ctx)
    if inp.bank_lines and ways.get("ledger") == "file":
        raise Refusal("Opening balances came from a file in this move; correct a bank balance with a journal.",
                      "open_items_by_import")


def _check_once(ctx: Ctx, inp: RecordOpeningPosition) -> None:
    """Bank and stock lines are posted once. A card with only old customer or supplier lines is let in again: it is
    how an old invoice or bill that was forgotten comes into the books, any time after the first card."""
    if not inp.bank_lines and not inp.stock_lines:
        return
    keys = _hand_operation_keys(ctx)
    if not keys:
        return
    if ctx.conn.execute(select(m.posting.c.id).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == ledger.OPENING,
        m.posting.c.operation_key.in_(keys)
    ).limit(1)).first():
        raise Refusal("These books already have an opening position. Use a normal journal for bank or equity corrections.",
                      "opening_already_exists")


def _opening_stands(ctx: Ctx) -> bool:
    """Whether these books already hold an opening posting (a card now adds to it, it does not start it)."""
    return ctx.conn.execute(select(m.posting.c.id).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == ledger.OPENING).limit(1)).first() is not None


def _live_customer_items(ctx: Ctx, customer_id: str) -> list[dict]:
    """The live open items of one customer: old items typed on a card and the invoices of the sales app
    (read only where that app's table is in these books), each with its number, old reference and amounts."""
    items = [{"number": row["source_number"], "reference": row["old_reference"], "amount": to_decimal(row["amount"]),
              "owed": to_decimal(row["outstanding"]), "what": "old invoice"}
             for row in ctx.conn.execute(select(m.customer_opening_receivable).where(
                 m.customer_opening_receivable.c.company_id == ctx.company_id,
                 m.customer_opening_receivable.c.customer_id == customer_id,
                 m.customer_opening_receivable.c.status == "open")).mappings()]
    invoice = db.metadata.tables.get("sales_invoice")
    if invoice is not None and inspect(ctx.conn).has_table(invoice.name):
        items += [{"number": row["number"], "reference": row["old_number"],
                   "amount": to_decimal(row["functional_total"]), "owed": to_decimal(row["functional_outstanding"]),
                   "what": "invoice"}
                  for row in ctx.conn.execute(select(invoice).where(
                      invoice.c.company_id == ctx.company_id, invoice.c.customer_id == customer_id,
                      invoice.c.status.in_(("submitted", "partly_paid")))).mappings()
                  if to_decimal(row["functional_outstanding"]) > 0]
    return items


def _live_supplier_items(ctx: Ctx, supplier_id: str) -> list[dict]:
    return [{"number": row["source_number"], "reference": row["old_reference"],
             "amount": to_decimal(row["functional_amount"]), "owed": to_decimal(row["functional_outstanding"]),
             "what": "old bill" if row["source_type"] == ledger.OPENING else "bill"}
            for row in ctx.conn.execute(select(supplier_payable).where(
                supplier_payable.c.company_id == ctx.company_id, supplier_payable.c.supplier_id == supplier_id,
                supplier_payable.c.status == "open")).mappings()]


def _described(item: dict) -> str:
    text = f"{item['what']} {item['number']}"
    if item["reference"]:
        text += f" (old reference {item['reference']})"
    return text


def _repeat_guards(ctx: Ctx, inp: RecordOpeningPosition, plan: "OpeningPlan") -> list[tuple[str, str, Decimal, Decimal]]:
    """The two guards against entering an old item twice, for each typed customer or supplier line.

    A line with an old reference that is the old reference of a live open item of the same party is refused,
    naming that item. A line without a reference, for the same party and the same amount as a live open item,
    goes in, and the card warns; the warnings come back as (party, description, amount of the item, what is
    still open on it)."""
    warned: list[tuple[str, str, Decimal, Decimal]] = []
    sides = ((inp.supplier_lines, plan.suppliers, _live_supplier_items, "A supplier starting figure"),
             (inp.customer_lines, plan.customers, _live_customer_items, "A customer starting figure"))
    for lines, parties, live, label in sides:
        for row, party in zip(lines, parties):
            if party["id"] is None:
                continue
            items = live(ctx, party["id"])
            reference = text_key(row.old_reference)
            if reference:
                for item in items:
                    if text_key(item["reference"]) == reference:
                        raise Refusal(
                            f"{party['name']} already has {_described(item)} open for "
                            f"{format(to_amount(item['owed'], ctx.currency), 'f')} {ctx.currency}, with the old reference "
                            f"{row.old_reference.strip()}. If this is the same one, do not enter it twice; "
                            "if it is another, give it its own reference.", "old_item_already_open")
                continue
            value = payables._amount(ctx, row.amount, label)
            for item in items:
                if value in (item["owed"], item["amount"]):
                    warned.append((party["name"], _described(item), item["amount"], item["owed"]))
                    break
    return warned


def _bank_account(ctx: Ctx, said: str) -> dict:
    rows = [dict(r) for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id)).mappings()]
    numbered = [a for a in rows if said == a["number"] or masters._norm(said) ==
                masters._norm(f"{a['number']} {a['name']}")]
    return numbered[0] if len(numbered) == 1 else masters._match(rows, said, "account")


def _default_bank_account(ctx: Ctx, field: str) -> dict:
    """The bank account when the owner named none: the marked default, else the only live bank or cash
    account, else a question."""
    rows = [dict(row) for row in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.account_type == "bank",
        m.account.c.is_group.is_(False)).order_by(m.account.c.number)).mappings()]
    live = [row for row in rows if not row["frozen"]]
    labels = [f"{row['number']} {row['name']}" for row in live]
    from .bank_default import default_bank_account

    default = default_bank_account(ctx, "core")
    if default is not None:
        hit = next((row for row in live if row["id"] == default["id"]), None)
        if hit is not None:
            return {**hit, "Detail": default["Detail"]}
    if len(live) == 1:
        return live[0]
    if not live:
        raise Refusal("Which bank or cash account holds the starting figure? There are no bank accounts.",
                      "account_missing", field=field)
    choices = [{"label": label, "ref": label} for label in labels]
    raise Refusal(f"Which bank or cash account holds the starting figure? {', '.join(labels)}",
                  "account_ambiguous", options=labels, field=field, choices=choices)


@dataclass
class OpeningPlan:
    date: date
    accounts: list[dict]
    lines: list[ledger.Line]
    total: Decimal
    read_set: list[tuple[str, str]]
    suppliers: list[dict]
    customers: list[dict]
    owed: Decimal
    equity: Decimal
    stock: dict | None
    new_customers: list[str]
    repeats: list[tuple[str, str, Decimal, Decimal]] = dc_field(default_factory=list)


def _one_name_each(customer: dict, said: str, noted: bool, earlier: list[tuple[str, bool]]) -> None:
    """Two lines of one customer stand as two old invoices when they give the same name; two lines that reach it
    by two names, one of them read as another ("Smith" and "Smith & Sons"), are refused."""
    for text, was_noted in earlier:
        if (noted or was_noted) and not masters._same_text(text, said):
            raise Refusal(f"{customer['name']} appears twice, as {text.strip()} and as {said.strip()}; give one "
                          "name for it on each line.", "duplicated_part")
    earlier.append((said, noted))


def _plan(ctx: Ctx, inp: RecordOpeningPosition) -> OpeningPlan:
    _check_ways(ctx, inp)
    if not inp.bank_lines and not inp.supplier_lines and not inp.stock_lines and not inp.customer_lines:
        raise Refusal("Tell me at least one starting figure for a bank, cash account, supplier, customer or stock.",
                      "empty_opening")
    year = ctx.conn.execute(select(m.fiscal_year).where(m.fiscal_year.c.company_id == ctx.company_id)
        .order_by(m.fiscal_year.c.start_date, m.fiscal_year.c.id).limit(1)).mappings().first()
    if year is None:
        raise Refusal("These books have no first fiscal year; set up the books first.", "no_fiscal_year")
    from .setup import books_start

    when = books_start(ctx)
    stock = None
    if inp.stock_lines:
        from .plugins import call_service
        stock = call_service(ctx, "core", "stock.plan_position_stock",
                             {"lines": [row.model_dump() for row in inp.stock_lines]})
    period = ledger.open_period(ctx, when)
    accounts, lines, seen = [], [], set()
    for index, line in enumerate(inp.bank_lines):
        try:
            amount = to_amount(line.amount, ctx.currency)
            if amount <= 0:
                raise MoneyError("amount must be positive")
        except MoneyError as exc:
            raise Refusal(f"An amount is not valid: {exc}.", "bad_amount") from None
        if line.account is None:
            account = _default_bank_account(ctx, f"bank_lines.{index}.account")
        else:
            account = _bank_account(ctx, line.account)
        if account["id"] in seen:
            raise Refusal(f"{account['name']} appears twice; give one starting figure for it.", "duplicated_part")
        seen.add(account["id"])
        accounts.append(account)
        lines.append(ledger.Line(account["id"], debit=amount))
    for account in accounts:
        if account["account_type"] not in ("bank", "cash"):
            raise Refusal(f"{account['name']} is not a bank or cash account.", "account_not_bank")
    if stock:
        for row in stock["lines"]:
            account = ctx.conn.execute(select(m.account).where(m.account.c.company_id == ctx.company_id,
                m.account.c.id == row["account"])).mappings().one()
            accounts.append(dict(account))
            lines.append(ledger.Line(account["id"], debit=Decimal(row["debit"])))
    total = sum((line.debit for line in lines), Decimal(0))
    suppliers = []
    for row in inp.supplier_lines:
        supplier = masters.find_supplier(ctx, row.supplier)
        if supplier["id"] in seen:
            raise Refusal(f"{supplier['name']} appears twice; give one starting figure for it.", "duplicated_part")
        seen.add(supplier["id"])
        amount = payables._amount(ctx, row.amount, "A supplier starting figure")
        payable = payables.payable_account(ctx)
        suppliers.append(supplier)
        accounts.append(payable)
        lines.append(ledger.Line(payable["id"], credit=amount, party_id=supplier["id"]))
    owed = sum((line.credit for line in lines), Decimal(0))
    customers: list[dict] = []
    new_customers: list[str] = []
    reached: dict[str, list[tuple[str, bool]]] = {}  # customer id: (text of a line, whether a note read it)
    for row in inp.customer_lines:
        notes = len(ctx.extra.get("read_as", []))
        try:
            customer = masters.find_customer(ctx, row.customer)
        except Refusal as exc:
            if exc.code != "customer_unknown":
                raise
            new_customers.append(row.customer)
            amount = payables._amount(ctx, row.amount, "A customer starting figure")
            receivable = ledger.account_by_type(ctx, "receivable")
            customers.append({"id": None, "name": row.customer})
            accounts.append(receivable)
            lines.append(ledger.Line(receivable["id"], debit=amount))
            total += amount
            continue
        noted = len(ctx.extra.get("read_as", [])) > notes
        _one_name_each(customer, row.customer, noted, reached.setdefault(customer["id"], []))
        amount = payables._amount(ctx, row.amount, "A customer starting figure")
        receivable = ledger.account_by_type(ctx, "receivable")
        customers.append(customer)
        accounts.append(receivable)
        lines.append(ledger.Line(receivable["id"], debit=amount, party_id=customer["id"]))
        total += amount
    starting_equity = total - owed
    equity = ledger.account_by_type(ctx, "opening_balance")
    if starting_equity:
        accounts.append(equity)
        lines.append(ledger.Line(equity["id"], credit=max(starting_equity, Decimal(0)),
                                 debit=max(-starting_equity, Decimal(0))))
    if new_customers:
        # A receivable line with no party cannot pass the ledger check, so the preview checks the balance
        # itself; the commit creates the customers first and then runs the normal check.
        total_debit = sum((line.debit for line in lines), Decimal(0))
        total_credit = sum((line.credit for line in lines), Decimal(0))
        if total_debit != total_credit:
            raise Refusal(f"Debits ({total_debit}) and credits ({total_credit}) do not match.", "unbalanced")
    else:
        # A preview validates the financial shape without granting posting authority.
        ledger.check_post(ctx, when, ledger.OPENING, None, lines, _opening_preview=True)
    rows = {("company", ctx.company_id), ("fiscal_year", year["id"]), ("fiscal_period", period["id"]),
            ("account", equity["id"])}
    rows.update(("account", account["id"]) for account in accounts)
    rows.update(("bank_account_detail", account["Detail"]) for account in accounts if "Detail" in account)
    rows.update(("party", supplier["id"]) for supplier in suppliers)
    rows.update(("party", customer["id"]) for customer in customers if customer["id"] is not None)
    if new_customers:
        # No party row exists to bind yet, so every existing customer is bound: anyone added before the
        # approval changes the read set and the card goes stale.
        rows.update(("party", row["id"]) for row in masters.customers(ctx))
    if stock:
        rows.update(tuple(row) for row in stock["read_set"])
    # External accounting mappings affect the ledger's destination and must be bound too.
    from .integration import system_of_record

    mode, external = system_of_record(ctx, "accounting")
    if mode == "external":
        rows.update(("account_map", key) for key in ctx.conn.execute(select(m.account_map.c.id).where(
            m.account_map.c.company_id == ctx.company_id, m.account_map.c.external_system == external,
            m.account_map.c.account_id.in_([a["id"] for a in accounts]))).scalars())
    plan = OpeningPlan(when, accounts, lines, total, sorted(rows), suppliers, customers, owed, starting_equity,
                       stock, new_customers)
    plan.repeats = _repeat_guards(ctx, inp, plan)
    return plan


def preview_opening(ctx: Ctx, inp: RecordOpeningPosition) -> Preview:
    # Proposal admission is separate from approval's locked preview comparison.
    # A competing opening is a stored business refusal in commit, not a stale card.
    _check_ways(ctx, inp)
    if not ctx.extra.get("approval_recheck"):
        _check_once(ctx, inp)
    plan = _plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Record opening position")
    sh.line("Date", f"{plan.date.day} {plan.date:%b %Y} (when these books start)")
    for account, line in zip(plan.accounts[:len(inp.bank_lines)], plan.lines[:len(inp.bank_lines)]):
        sh.line(account["name"], f"{sh.amount(line.debit)} {ctx.currency}")
    for index, row in enumerate(inp.bank_lines):
        if row.account is None:
            account = plan.accounts[index]
            label = f"{account['number']} {account['name']}"
            if "Detail" in account:
                sh.filled(f"bank_lines.{index}.account", label, "default_account",
                          f"{label}: you did not name a bank account, and it is the default bank account.")
            else:
                sh.filled(f"bank_lines.{index}.account", label, "only_one",
                          f"{label}: you did not name a bank account, and it is the only one.")
    if plan.stock:
        for row in plan.stock["details"]:
            sh.line(row["item"], f"{row['quantity']} in {row['warehouse']} at "
                    f"{sh.unit_price(Decimal(row['rate']))} {ctx.currency}: "
                    f"{sh.amount(Decimal(row['value']))} {ctx.currency}")
    for supplier, row in zip(plan.suppliers, inp.supplier_lines):
        value = payables._amount(ctx, row.amount, "A supplier starting figure")
        detail = f"{sh.amount(value)} {ctx.currency}"
        if row.old_reference:
            detail += f"; old reference: {row.old_reference}"
        if row.due_date:
            detail += f"; due {row.due_date.isoformat()}"
        sh.line(supplier["name"], detail)
    for customer, row in zip(plan.customers, inp.customer_lines):
        value = payables._amount(ctx, row.amount, "A customer starting figure")
        detail = f"{sh.amount(value)} {ctx.currency}"
        if row.old_reference:
            detail += f"; old reference: {row.old_reference}"
        if row.due_date:
            detail += f"; due {row.due_date.isoformat()}"
        sh.line(customer["name"], detail)
    sh.line("Total starting value", f"{sh.amount(plan.total)} {ctx.currency}")
    sh.line("Total owed to suppliers", f"{sh.amount(plan.owed)} {ctx.currency}")
    later = _opening_stands(ctx)
    if later:
        sh.line(EQUITY_NAME, "change to the opening equity, from what this card adds and what it owes: "
                f"{sh.amount(plan.equity)} {ctx.currency}")
    else:
        sh.line(EQUITY_NAME, "what the business owns minus what it owes, at the start: "
                f"{sh.amount(plan.equity)} {ctx.currency}")
    parties: list[str | None] = [None] * len(plan.lines)
    at = len(inp.bank_lines) + (len(plan.stock["lines"]) if plan.stock else 0)
    for offset, supplier in enumerate(plan.suppliers):
        parties[at + offset] = supplier["name"]
    at += len(inp.supplier_lines)
    for offset, customer in enumerate(plan.customers):
        parties[at + offset] = customer["name"]
    for (account, line), party_name in zip(zip(plan.accounts, plan.lines), parties):
        name = EQUITY_NAME if account["account_type"] == "opening_balance" else account["name"]
        if party_name:
            name += " — " + party_name
        side, value = ("credit", line.credit) if line.credit else ("debit", line.debit)
        sh.book(f"{account['number']} {name}: {side} {sh.amount(value)} {ctx.currency}")
    for name in dict.fromkeys(plan.new_customers):
        sh.warning(f"{name} is not a customer yet; approving this card adds it as one.")
    for party, item, whole, owed in plan.repeats:
        if owed != whole:
            sh.warning(f"{party} already has {item} for {sh.amount(whole)} {ctx.currency}, "
                       f"{sh.amount(owed)} {ctx.currency} still open; if this line is the same one, leave it out, "
                       "or it is counted twice.")
        else:
            sh.warning(f"{party} already has {item} open for {sh.amount(owed)} {ctx.currency}; if this line is the "
                       "same one, leave it out, or it is counted twice.")
    if inp.customer_lines or inp.supplier_lines:
        from . import earlier_books

        late = earlier_books.late_warning(ctx)
        if late:
            sh.warning(late)
    sh.warning("You or your accountant can split this into capital and retained earnings later.")
    if plan.equity < 0 and not later:
        sh.warning("The business owes more than it has at the start.")
    sh.footer("The bank and stock figures of the opening position can be posted once. An old invoice or bill that was forgotten can still be added on another card. Later bank or equity corrections use a normal journal in an open period. For a wrong supplier amount, pay or reverse against the actual items, or ask your accountant; do not journal the payable account.")
    card = sh.card()
    # the approval amount: the opening posting's total debit, as its book lines show it
    debit = sum((line.debit for line in plan.lines), Decimal(0))
    return Preview(card, hashlib.sha256(json.dumps(card.as_dict(), sort_keys=True).encode()).hexdigest(),
                   needs=ApprovalNeeds(amount=debit))


def opening_read_set(ctx: Ctx, inp: RecordOpeningPosition) -> list[tuple[str, str]]:
    return _plan(ctx, inp).read_set


def next_opening_number(ctx: Ctx, posting_date: date) -> str:
    """The next number of the shared opening series (the hand position and the balances file are one series).
    The only caller of next_number with "OP"."""
    return next_number(ctx, "OP", posting_date)


def _batch_number(ctx: Ctx) -> str:
    """Called by approval before the chain lock, inside the opening effect savepoint."""
    when = ctx.conn.execute(select(m.fiscal_year.c.start_date).where(
        m.fiscal_year.c.company_id == ctx.company_id).order_by(
        m.fiscal_year.c.start_date, m.fiscal_year.c.id).limit(1)).scalar_one()
    return next_opening_number(ctx, when)


def commit_opening(ctx: Ctx, inp: RecordOpeningPosition, key: str) -> Result:
    from . import approvals

    approval_id = approvals.committing(ctx)
    row = ctx.conn.execute(select(m.approval).where(m.approval.c.id == approval_id)).mappings().first() if approval_id else None
    if (row is None or row["status"] != "consumed" or row["company_id"] != ctx.company_id
            or row["contract"] != NAME or row["operation_key"] != key
            or RecordOpeningPosition.model_validate_json(row["args_json"]) != inp):
        raise Refusal("An opening position needs its own approved card.", "not_approved")
    ledger.lock_chain(ctx)
    _check_ways(ctx, inp)
    _check_once(ctx, inp)
    plan = _plan(ctx, inp)
    if plan.new_customers:
        from .core_contracts import AddCustomer, _customer_plan

        created: set[str] = set()
        for name in plan.new_customers:
            if name in created:
                continue
            created.add(name)
            sub = AddCustomer(name=name)
            _customer_plan(ctx, sub)
            pid = masters.create_party(ctx, "customer", name)
            audit(ctx, "add_customer", "party", pid, detail={"name": name, "email": None, "city": None})
        plan = _plan(ctx, inp)
    voucher_id = new_id()
    number = ctx.extra.get("opening_batch_number")
    if not number:
        raise Refusal("An opening position needs its approved batch number.", "not_approved")
    posting = ledger.post(ctx, plan.date, ledger.OPENING, voucher_id, plan.lines, memo=number, operation_key=key)
    if plan.stock:
        from .plugins import call_service
        call_service(ctx, "core", "stock.write_position_stock", {
            "lines": [row.model_dump() for row in inp.stock_lines],
            "voucher_id": voucher_id, "number": number})
    token = _opening_item_commit.set(ctx)
    try:
        for sequence, (supplier, row) in enumerate(zip(plan.suppliers, inp.supplier_lines), 1):
            control_no = len(inp.bank_lines) + len(inp.stock_lines) + sequence
            line = payables.open_item(ctx, supplier_id=supplier["id"], source_type=ledger.OPENING,
                source_id=new_id(), source_number=number, posting_date=plan.date, amount=row.amount,
                posting_id=posting.posting_id, control_line_no=control_no, source_voucher_id=voucher_id,
                opening_sequence=sequence, old_reference=row.old_reference, due_date=row.due_date)
            if line != plan.lines[control_no - 1]:
                raise Refusal("The supplier starting figure changed; nothing was saved.", "conflict")
        for sequence, (customer, row) in enumerate(zip(plan.customers, inp.customer_lines), 1):
            control_no = len(inp.bank_lines) + len(inp.stock_lines) + len(inp.supplier_lines) + sequence
            value = payables._amount(ctx, row.amount, "A customer starting figure")
            ctx.conn.execute(m.customer_opening_receivable.insert().values(
                id=new_id(), company_id=ctx.company_id, customer_id=customer["id"], source_type="opening",
                source_id=new_id(), source_number=number, posting_date=plan.date, currency=ctx.currency,
                amount=value, outstanding=value, status="open", created_at=now(), posting_id=posting.posting_id,
                control_line_no=control_no, source_voucher_id=voucher_id, opening_sequence=sequence,
                old_reference=row.old_reference, due_date=row.due_date))
    finally:
        _opening_item_commit.reset(token)
    sh = Shown(ctx.currency)
    amount = sh.amount(plan.total, "value")
    owed = sh.amount(plan.owed, "value")
    equity = sh.amount(plan.equity, "value")
    return Result(f"Recorded the opening position dated {plan.date.day} {plan.date:%b %Y}: "
                  f"total starting value {amount} {ctx.currency}, total owed to suppliers {owed} {ctx.currency}, "
                  f"{EQUITY_NAME.lower()} {equity} {ctx.currency}.",
                  {"voucher_type": ledger.OPENING, "voucher_id": voucher_id, "posting_id": posting.posting_id,
                   "posting_date": plan.date.isoformat(), "number": number}, [amount, owed, equity], sh.amounts)


class OpeningBalancesLine(ServiceModel):
    account_id: str
    debit: Money | None = None
    credit: Money | None = None


class OpeningBalancesInput(ServiceModel):
    lines: list[OpeningBalancesLine] = Field(min_length=1, max_length=500)
    source_label: str = Field(min_length=1, max_length=200)


class OpeningBalancesOutput(PreviewBase):
    """The one opening voucher: its number and voucher id (none in the preview) and its date, beside the posting
    lines, the rows it read and the card's rows."""

    number: str | None = None
    voucher_id: str | None = None
    date: str


@dataclass
class BalancesPlan:
    date: date
    lines: list[ledger.Line]
    accounts: list[dict]
    read_set: list[tuple[str, str]]


def _balances_side(ctx: Ctx, money: Money | None, index: int, side: str) -> Decimal:
    if money is None:
        return ledger.ZERO
    if money.currency != ctx.currency:
        raise Refusal(f"Each balance is in {ctx.currency}.", "currency_mismatch", field=f"lines.{index}.{side}")
    return money.value


def _plan_balances(ctx: Ctx, inp: OpeningBalancesInput) -> BalancesPlan:
    if opening_ways(ctx).get("ledger") == "hand":
        raise Refusal("The opening position already holds bank balances; import the rest by hand or wipe the books first.",
                      "open_items_by_opening")
    files = _file_opening_postings(ctx)
    if files:
        raise Refusal(BALANCES_ALREADY_IMPORTED_TEXT.format(files[0]["memo"] or files[0]["voucher_id"]),
                      "balances_already_imported")
    year = ctx.conn.execute(select(m.fiscal_year).where(m.fiscal_year.c.company_id == ctx.company_id)
        .order_by(m.fiscal_year.c.start_date, m.fiscal_year.c.id).limit(1)).mappings().first()
    if year is None:
        raise Refusal("These books have no first fiscal year; set up the books first.", "no_fiscal_year")
    from .setup import books_start

    when = books_start(ctx)
    accounts: list[dict] = []
    lines: list[ledger.Line] = []
    for index, line in enumerate(inp.lines):
        debit = _balances_side(ctx, line.debit, index, "debit")
        credit = _balances_side(ctx, line.credit, index, "credit")
        row = ctx.conn.execute(select(m.account).where(
            m.account.c.company_id == ctx.company_id, m.account.c.id == line.account_id)).mappings().first()
        if row is None:
            raise Refusal("A line uses an account that is not in this company.", "foreign_account",
                          field=f"lines.{index}.account_id")
        account = dict(row)
        if account["is_group"]:
            raise Refusal(f"{account['number']} {account['name']} is a group account; post to one of its accounts.",
                          "group_account", field=f"lines.{index}.account_id")
        role = account["account_type"]
        if role in BALANCES_CHECK_ROLES:
            raise Refusal(f"{account['number']} {account['name']} is a check row; its balance comes from "
                          f"{_CHECK_ROW_SOURCES[role]}.", "check_row", field=f"lines.{index}.account_id")
        accounts.append(account)
        lines.append(ledger.Line(account["id"], debit=debit, credit=credit))
    clean = ledger.check_post(ctx, when, ledger.OPENING, None, lines)
    period = ledger.open_period(ctx, when)
    rows = {("company", ctx.company_id), ("fiscal_year", year["id"]), ("fiscal_period", period["id"]),
            ("posting_chain_head", ctx.company_id)}
    rows.update(("account", a["id"]) for a in accounts)
    return BalancesPlan(when, clean, accounts, sorted(rows))


def _balances_output(ctx: Ctx, plan: BalancesPlan, number: str | None, voucher_id: str | None) -> dict:
    lines, rows = [], [{"label": "Date", "value": plan.date.isoformat()}]
    if number:
        rows.append({"label": "Number", "value": number})
    for account, line in zip(plan.accounts, plan.lines):
        lines.append({"account_number": account["number"], "account_name": account["name"],
                      "debit": format(line.debit, "f"), "credit": format(line.credit, "f"), "party": ""})
        side, value = ("debit", line.debit) if line.debit > 0 else ("credit", line.credit)
        rows.append({"label": f"{account['number']} {account['name']}",
                     "value": f"{side} {format(value, 'f')} {ctx.currency}"})
    return {"number": number, "voucher_id": voucher_id, "date": plan.date.isoformat(), "lines": lines,
            "read_set": [[table, key] for table, key in plan.read_set], "card_rows": rows}


def preview_opening_balances(ctx: Ctx, inp: OpeningBalancesInput) -> dict:
    """What the opening voucher would post, without writing and without taking a number."""
    return _balances_output(ctx, _plan_balances(ctx, inp), None, None)


def make_opening_balances(ctx: Ctx, inp: OpeningBalancesInput) -> dict:
    """Plan the opening voucher again and post it on the books' start, in the caller's approved commit.

    A caller lists this as an optional use; core is never in a plugin's depends.
    """
    from . import approvals
    from .plugin_text import say

    if approvals.committing(ctx) is None:
        raise Refusal(say("plugin_boundary_failed"), "service_outside_commit")
    ledger.lock_chain(ctx)
    plan = _plan_balances(ctx, inp)
    number = next_opening_number(ctx, plan.date)
    voucher_id = new_id()
    posted = ledger.post(ctx, plan.date, ledger.OPENING, voucher_id, plan.lines, memo=number, operation_key=None)
    audit(ctx, "make_opening_balances", ledger.OPENING, voucher_id,
          detail={"number": number, "posting_id": posted.posting_id,
                  "calling_plugin": card_plugin(ctx), "source_label": inp.source_label})
    return _balances_output(ctx, plan, number, voucher_id)


PREVIEW_OPENING_BALANCES = Service("preview_opening_balances", "read", OpeningBalancesInput,
                                   OpeningBalancesOutput, preview_opening_balances)
MAKE_OPENING_BALANCES = Service("make_opening_balances", "write", OpeningBalancesInput,
                                OpeningBalancesOutput, make_opening_balances)
SERVICES = [PREVIEW_OPENING_BALANCES, MAKE_OPENING_BALANCES]


def find_opening(ctx: Ctx, key: str) -> Result | None:
    raw = ctx.conn.execute(select(m.operation_outcome.c.result_json).join(
        m.approval, m.approval.c.id == m.operation_outcome.c.approval_id).where(
        m.operation_outcome.c.company_id == ctx.company_id, m.operation_outcome.c.key == key,
        m.operation_outcome.c.status == "committed", m.approval.c.contract == NAME)).scalar_one_or_none()
    if raw is None:
        return None
    result = json.loads(raw)
    return Result(result["text"], result.get("data", {}), result.get("figures", []),
                  [Amount(**a) for a in result.get("amounts", [])])


CONTRACT = WriteContract(NAME, "core", "write", "Record the opening position: starting bank and cash balances (bank_lines), what suppliers were owed (supplier_lines), what customers owed (customer_lines), and stock on hand (stock_lines), with owner's equity derived.",
    RecordOpeningPosition, preview=preview_opening, commit=commit_opening, read_set=opening_read_set,
    find_by_operation_key=find_opening, moves_money=True, amounts=("value",),
    planned=None, plain="record an opening position", planned_name="recording an opening position", policy_class="ask")

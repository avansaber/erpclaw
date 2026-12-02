"""Submit a draft supplier bill: planning and the public purchases-owned contract.

Mirrors the sales side (submit_invoice): find the draft by its number,
check it is submittable, preview the posting, then commit under the
chain-head lock. A bill never posts stock: on submit it posts expense
debits against one payable credit and opens one supplier_payable row.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import hashlib
import json
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import dimensions, ledger, payables
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import Input as ContractInput, Preview, Result, Shown, WriteContract
from erpclaw_core.db import metadata
from erpclaw_core.money import fmt, quantize, to_amount, to_decimal
from erpclaw_core.plugins import call_service

from . import tables as t
from .bill_tax import input_tax_lines

NAME = "submit_bill"
VOUCHER = "supplier_bill"
SPECIAL_LEAVES = ("6810", "6820", "6900")

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _display(iso) -> str:
    day = iso if isinstance(iso, date) else date.fromisoformat(iso)
    return f"{day.day} {_MONTHS[day.month - 1]} {day.year}"


def _convert(ctx: Ctx, foreign: Decimal, bill_currency: str, rate_spelling: str) -> Decimal:
    out = call_service(ctx, "purchases", "currency.convert", {
        "amount": {"value": format(foreign, "f"), "currency": bill_currency},
        "rate": rate_spelling, "currency": ctx.currency})
    return to_decimal(out["value"]["value"])


def _rate_label(ctx: Ctx, bill: dict, bill_currency: str, rate_spelling: str) -> str:
    """The Rate row, as the bill was recorded: the stored spelling with "(stored <date>)" when the
    stored rate at the bill date is the bill's rate, else "(custom)". The draft's rate is the rate."""
    try:
        found = call_service(ctx, "purchases", "currency.lookup_rate",
                             {"currency": bill_currency, "date": bill["bill_date"].isoformat()})
    except Refusal as exc:
        if exc.code == "no_rate":
            return f"1 {bill_currency} = {rate_spelling} {ctx.currency} (custom)"
        raise
    if Decimal(found["rate"]) == to_decimal(bill["rate"]):
        return (f"1 {bill_currency} = {rate_spelling} {ctx.currency} "
                f"(stored {_display(found['rate_date'])})")
    return f"1 {bill_currency} = {rate_spelling} {ctx.currency} (custom)"


class SubmitBillInput(ContractInput):
    bill: str = Field(max_length=30,
                      description="The draft bill's number as the owner named it, e.g. BILL-2026-00003.")


def _bill_labels(ctx: Ctx, bills: list[dict]) -> tuple[list[str], list[dict]]:
    """Each bill as a choice labels it: its number, supplier and total."""
    names = dict(ctx.conn.execute(select(m.party.c.id, m.party.c.name).where(
        m.party.c.company_id == ctx.company_id)).all())
    labels = []
    for bill in bills:
        currency = bill.get("currency") or ctx.currency
        supplier = names.get(bill["supplier_id"], bill["supplier_id"])
        labels.append(f"{bill['number']} ({supplier}, {fmt(bill['total'], currency)} {currency})")
    return labels, [{"label": lb, "ref": bill["number"]} for lb, bill in zip(labels, bills)]


def find_bill(ctx: Ctx, said: str, states: tuple[str, ...]) -> dict:
    """The bill the owner named: exact (case-insensitive) or the trailing-digits short form. The action decides
    which states fit (`states`): submit and delete offer drafts, cancel offers submitted. An exact number, and a
    short number fitting one bill, return that bill whatever its state, so the caller can say why it does not
    fit. A short number fitting two or more bills, and a number fitting nothing, come back with choices from
    those states only: the fitting bills of those states, else the newest of those states by date, at most 10.
    When none of those states exists, there are no choices and the text names the state."""
    s = said.strip().upper()
    rows = [dict(r) for r in ctx.conn.execute(select(t.purchase_bill).where(
        t.purchase_bill.c.company_id == ctx.company_id)).mappings()]
    exact = [r for r in rows if r["number"].upper() == s]
    if exact:
        return exact[0]
    tail = [r for r in rows if s.isdigit() and r["number"].endswith(f"-{int(s):05d}")]
    if len(tail) == 1:
        return tail[0]
    if len(tail) >= 2:
        fitting_all = sorted([r for r in tail if r["status"] in states],
                             key=lambda r: (r["bill_date"], r["number"]), reverse=True)
        if len(fitting_all) == 1:
            return fitting_all[0]
        if len(fitting_all) >= 2:
            fitting = fitting_all[:10]
            labels, choices = _bill_labels(ctx, fitting)
            raise Refusal(f"More than one bill ends in '{said}': {'; '.join(labels)}. Which one?",
                          "bill_unknown", options=labels, field="bill", choices=choices)
    wanted = [r for r in rows if r["status"] in states]
    if not wanted:
        if len(states) == 1:
            raise Refusal(f"The books have no {states[0]} bills.", "bill_unknown")
        raise Refusal("The books have no bills.", "bill_unknown")
    newest = sorted(wanted, key=lambda r: (r["bill_date"], r["number"]), reverse=True)[:10]
    labels, choices = _bill_labels(ctx, newest)
    raise Refusal(f"I can't find bill '{said}'. The newest bills are: {'; '.join(labels)}. Which one?",
                  "bill_unknown", options=labels, field="bill", choices=choices)


def bill_lines(ctx: Ctx, bill_id: str) -> list[dict]:
    """A bill's lines in their order on it (older lines, which have no number, by id)."""
    return [dict(r) for r in ctx.conn.execute(select(t.purchase_bill_line).where(
        t.purchase_bill_line.c.company_id == ctx.company_id,
        t.purchase_bill_line.c.bill_id == bill_id
    ).order_by(t.purchase_bill_line.c.line_no.asc().nulls_last(),
               t.purchase_bill_line.c.id)).mappings()]


def _stored_taxes(ctx: Ctx, bill_id: str) -> tuple[list[dict], list[str]]:
    """The stored `tax_line` rows for this draft: the tax-kind rows with their
    tax names and whether each is included in the price, ordered by line then
    name, and every stored row id. Submit never recomputes; no rows means no
    taxes."""
    line_table = metadata.tables.get("tax_line")
    if line_table is None:
        return [], []
    rows = [dict(row) for row in ctx.conn.execute(select(line_table).where(
        line_table.c.company_id == ctx.company_id,
        line_table.c.voucher_type == VOUCHER,
        line_table.c.voucher_id == bill_id)).mappings()]
    if not rows:
        return [], []
    names: dict[str, str] = {}
    included: dict[str, bool] = {}
    rate_table = metadata.tables.get("tax_rate")
    if rate_table is not None:
        for rid, name, flag in ctx.conn.execute(select(
                rate_table.c.id, rate_table.c.name, rate_table.c.price_included).where(
                rate_table.c.company_id == ctx.company_id)).all():
            names[rid], included[rid] = name, bool(flag)
    taxed = [dict(row, name=names.get(row["tax_rate_id"], row["tax_rate_id"]),
                  included=included.get(row["tax_rate_id"], False))
             for row in rows if row["kind"] == "tax"]
    taxed.sort(key=lambda row: (row["line_no"], row["name"]))
    return taxed, sorted(row["id"] for row in rows)


def _line_bases(lines: list[dict], taxed: list[dict]) -> list[Decimal]:
    """Each line's base, in line order: its net less the taxes included in its price (base +
    included amount = net), as the create path debits the expense."""
    included: dict[int, Decimal] = {}
    for row in taxed:
        if row["included"]:
            included[row["line_no"]] = included.get(row["line_no"], Decimal(0)) + to_decimal(row["amount"])
    return [to_decimal(ln["amount"]) - included.get(ln["line_no"] if ln["line_no"] is not None else num,
                                                     Decimal(0))
            for num, ln in enumerate(lines, 1)]


def check_draft(ctx: Ctx, bill: dict) -> list[dict]:
    """The refusals before a draft is submitted; returns its lines. The lines' nets plus the added taxes make
    the total: a tax included in the price is inside its line's net already."""
    if bill["company_id"] != ctx.company_id:
        raise Refusal("That bill belongs to another company.", "bill_unknown")
    if bill["status"] != "draft":
        raise Refusal(f"{bill['number']} is not a draft, so it can't be submitted.", "not_a_draft")
    ledger.open_period(ctx, bill["bill_date"])
    lines = bill_lines(ctx, bill["id"])
    taxed, _ = _stored_taxes(ctx, bill["id"])
    bills_total = sum((ln["amount"] for ln in lines), Decimal(0)) + sum(
        (row["amount"] for row in taxed if not row["included"]), Decimal(0))
    if not lines or bills_total != bill["total"]:
        raise Refusal(f"{bill['number']}'s lines do not add up to its total, so it can't be submitted.",
                      "lines_differ")
    return lines


def _check_expense(account: dict) -> None:
    if account["is_group"] or account["frozen"] or account["root_type"] != "expense" \
            or account["number"] in SPECIAL_LEAVES:
        raise Refusal(f"{account['number']} {account['name']} is not a usable expense account.",
                      "account_not_expense")


@dataclass
class SubmitPlan:
    bill: dict
    supplier: dict
    period: dict
    payable: dict
    lines: list[tuple[dict, Decimal, str | None, Decimal | None]]
    total: Decimal
    owed_after: Decimal
    posting: list[ledger.Line]
    read_set: list[tuple[str, str]]
    bill_currency: str = ""
    rate: Decimal | None = None
    rate_spelling: str | None = None
    functional_total: Decimal | None = None
    exchange: dict | None = None
    line_taxes: tuple = ()
    by_tax: tuple = ()
    untaxed: Decimal | None = None
    tax_functionals: tuple = ()
    bases: tuple = ()  # per line: (the expense leg's base, its books figure or None at home)
    tags: tuple = ()  # each line's tags, kind name to value row, in line order


def _submit_plan(ctx: Ctx, bill: dict, lines: list[dict]) -> SubmitPlan:
    supplier = payables._supplier(ctx, bill["supplier_id"])
    period = dict(ledger.open_period(ctx, bill["bill_date"]))
    payable = payables.payable_account(ctx)
    rows = {("company", ctx.company_id), ("party", supplier["id"]),
            ("fiscal_period", period["id"]), ("account", payable["id"]),
            ("purchase_bill", bill["id"])}
    bill_currency = bill.get("currency") or ctx.currency
    home = bill_currency == ctx.currency
    rate = to_decimal(bill["rate"]) if not home else None
    rate_spelling = format(rate, "f") if rate is not None else None
    functional_total = bill.get("functional_total") if not home else None
    taxed, stored_ids = _stored_taxes(ctx, bill["id"])
    for stored_id in stored_ids:
        rows.add(("tax_line", stored_id))
    by_no: dict[int, list] = {}
    for row in taxed:
        by_no.setdefault(row["line_no"], []).append({
            "tax_id": row["tax_rate_id"], "name": row["name"],
            "base": row["base"], "amount": row["amount"]})
    line_taxes = tuple(tuple(by_no.get(num, ())) for num in range(1, len(lines) + 1))
    agg: dict[str, dict] = {}
    for slot in line_taxes:
        for item in slot:
            row = agg.setdefault(item["tax_id"], {"tax_id": item["tax_id"], "name": item["name"],
                                                 "base": Decimal(0), "amount": Decimal(0)})
            row["base"] += item["base"]
            row["amount"] += item["amount"]
    # a tax that comes to 0.00 (a 0% rate) posts no ledger line: the ledger takes no line without a side
    by_tax = tuple(agg[key] for key in sorted(agg, key=lambda key: agg[key]["name"]) if agg[key]["amount"] != 0)
    planned = []
    for ln in lines:
        row = ctx.conn.execute(select(m.account).where(
            m.account.c.company_id == ctx.company_id,
            m.account.c.id == ln["account_id"])).mappings().first()
        if row is None:
            raise Refusal(f"I can't find an account called '{ln['account_id']}'.", "account_unknown")
        account = dict(row)
        _check_expense(account)
        foreign = to_amount(ln["amount"], bill_currency)
        functional = None if home else _convert(ctx, foreign, bill_currency, rate_spelling or "")
        planned.append((account, foreign, ln["note"], functional))
        rows.add(("account", account["id"]))
        rows.add(("purchase_bill_line", ln["id"]))
    named = dimensions.names_of(ctx, [ln["dimension_set_id"] for ln in lines])
    maps = [named[ln["dimension_set_id"]] if ln["dimension_set_id"] else None for ln in lines]
    tags = tuple(dimensions.validate(ctx, mapping) for mapping in maps)
    for tag in tags:
        for value in tag.values():
            rows.add(("dimension_value", value["id"]))
    bases = tuple((base, None if home else _convert(ctx, base, bill_currency, rate_spelling or ""))
                  for base in _line_bases(lines, taxed))
    total = bill["total"]
    untaxed = total - sum((item["amount"] for item in by_tax), Decimal(0)) if by_tax else None
    tax_functionals: list = []
    exchange = None
    if home:
        posting = [ledger.Line(acct["id"], debit=base, dimensions=mapping)
                   for (acct, _, _, _), (base, _), mapping in zip(planned, bases, maps)]
        posting += input_tax_lines(
            ctx, [(item["tax_id"], item["name"], item["amount"]) for item in by_tax])
        posting.append(ledger.Line(payable["id"], credit=total, party_id=supplier["id"]))
        items = payables.open_items(ctx, supplier["id"])
        # "Owed after" is books money: each open item at its books figure.
        owed_after = sum((to_amount(row["functional_outstanding"], ctx.currency) for row in items), total)
    else:
        assert rate is not None and rate_spelling is not None and functional_total is not None
        zero = quantize(Decimal(0), ctx.currency)
        posting = [ledger.Line(acct["id"], debit=base, currency=bill_currency, rate=rate,
                               functional_debit=func, functional_credit=zero, dimensions=mapping)
                   for (acct, _, _, _), (base, func), mapping in zip(planned, bases, maps)]
        tax_functionals = [_convert(ctx, item["amount"], bill_currency, rate_spelling or "")
                           for item in by_tax]
        for tax_line, func in zip(input_tax_lines(
                ctx, [(item["tax_id"], item["name"], item["amount"]) for item in by_tax]),
                tax_functionals):
            posting.append(ledger.Line(tax_line.account_id, debit=tax_line.debit,
                                       currency=bill_currency, rate=rate,
                                       functional_debit=func, functional_credit=zero))
        posting.append(ledger.Line(payable["id"], credit=total, party_id=supplier["id"],
                                   currency=bill_currency, rate=rate,
                                   functional_debit=zero, functional_credit=functional_total))
        remainder = sum((func for _, func in bases), Decimal(0)) + sum(
            tax_functionals, Decimal(0)) - functional_total
        if remainder != 0:
            exchange = ledger.account_by_type(ctx, "exchange_gain_loss_realised")
            if remainder > 0:
                posting.append(ledger.Line(exchange["id"], credit=remainder))
            else:
                posting.append(ledger.Line(exchange["id"], debit=-remainder))
        items = payables.open_items(ctx, supplier["id"])
        owed_after = sum((to_amount(row.get("functional_outstanding", row["outstanding"]), ctx.currency)
                          for row in items), functional_total)
    return SubmitPlan(bill, supplier, period, payable, planned, total, owed_after, posting, sorted(rows),
                      bill_currency, rate, rate_spelling, functional_total, exchange,
                      line_taxes if taxed else (), by_tax, untaxed, tuple(tax_functionals), bases, tags)


def preview_submit(ctx: Ctx, inp: SubmitBillInput) -> Preview:
    bill = find_bill(ctx, inp.bill, ("draft",))
    lines = check_draft(ctx, bill)
    plan = _submit_plan(ctx, bill, lines)
    ledger.check_post(ctx, bill["bill_date"], VOUCHER, bill["id"], plan.posting)
    sh = Shown(ctx.currency)
    home = plan.bill_currency == ctx.currency
    sh.line("Bill", bill["number"])
    sh.line("Supplier", plan.supplier["name"])
    if not home:
        assert plan.rate_spelling is not None
        sh.line("Currency", plan.bill_currency)
        sh.line("Rate", _rate_label(ctx, bill, plan.bill_currency, plan.rate_spelling))
    sh.line("Date", f"{bill['bill_date']:%d %b %Y}")
    sh.line("Due", f"{bill['due_date']:%d %b %Y}")
    if bill["reference"]:
        sh.line("Reference", bill["reference"])
    if home:
        for num, (account, amount, note, _) in enumerate(plan.lines):
            shown = sh.amount(amount)
            if plan.line_taxes:
                for item in plan.line_taxes[num]:
                    shown += f" plus {item['name']} {sh.amount(item['amount'])}"
            value = f"{shown}, {note}" if note else shown
            tag = plan.tags[num]
            if tag:
                value += f"; tags {dimensions.card_tags({name: row['name'] for name, row in tag.items()})}"
            sh.line(account["name"], value)
        if plan.by_tax:
            assert plan.untaxed is not None
            sh.line("Untaxed", f"{sh.amount(plan.untaxed)} {ctx.currency}")
            for item in plan.by_tax:
                base_shown = sh.amount(item["base"])
                amount_shown = sh.amount(item["amount"])
                sh.line("Tax", f"{item['name']} on {base_shown} = {amount_shown}")
        sh.line("Total", f"{sh.amount(plan.total)} {ctx.currency}")
    else:
        for num, (account, amount, note, functional) in enumerate(plan.lines):
            foreign_text = fmt(amount, plan.bill_currency)
            functional_text = sh.amount(functional or Decimal(0))
            value = f"{foreign_text} {plan.bill_currency} = {functional_text} {ctx.currency}"
            if plan.line_taxes:
                for item in plan.line_taxes[num]:
                    value += f" plus {item['name']} {fmt(item['amount'], plan.bill_currency)}"
            value = f"{value}, {note}" if note else value
            tag = plan.tags[num]
            if tag:
                value += f"; tags {dimensions.card_tags({name: row['name'] for name, row in tag.items()})}"
            sh.line(account["name"], value)
        if plan.by_tax:
            assert plan.untaxed is not None
            func_untaxed = _convert(ctx, plan.untaxed, plan.bill_currency, plan.rate_spelling or "")
            sh.line("Untaxed", f"{fmt(plan.untaxed, plan.bill_currency)} {plan.bill_currency} = "
                               f"{sh.amount(func_untaxed)} {ctx.currency}")
            for item, func in zip(plan.by_tax, plan.tax_functionals):
                sh.line("Tax", f"{item['name']} on {fmt(item['base'], plan.bill_currency)} "
                               f"{plan.bill_currency} = {sh.amount(func)} {ctx.currency}")
        foreign_total = fmt(plan.total, plan.bill_currency)
        functional_total = sh.amount(plan.functional_total or Decimal(0))
        sh.line("Total", f"{foreign_total} {plan.bill_currency} = {functional_total} {ctx.currency}")
    sh.line("Owed to this supplier after this bill", f"{sh.amount(plan.owed_after)} {ctx.currency}")
    if home:
        for num, ((account, _, _, _), (base, _)) in enumerate(zip(plan.lines, plan.bases)):
            row = f"{account['name']} ({account['number']}) +{sh.amount(base)}"
            tag = plan.tags[num]
            if tag:
                row += f"; tags {dimensions.card_tags({name: r['name'] for name, r in tag.items()})}"
            sh.book(row)
        for item in plan.by_tax:
            sh.book(f"{item['name']} +{sh.amount(item['amount'])}")
        sh.book(f"{plan.payable['name']} ({plan.supplier['name']}) +{sh.amount(plan.total)}")
    else:
        for num, ((account, _, _, _), (base, functional)) in enumerate(zip(plan.lines, plan.bases)):
            foreign_text = fmt(base, plan.bill_currency)
            functional_text = sh.amount(functional or Decimal(0))
            row = (f"{account['name']} ({account['number']}) "
                   f"+{foreign_text} {plan.bill_currency} = {functional_text} {ctx.currency}")
            tag = plan.tags[num]
            if tag:
                row += f"; tags {dimensions.card_tags({name: r['name'] for name, r in tag.items()})}"
            sh.book(row)
        for item, func in zip(plan.by_tax, plan.tax_functionals):
            foreign_text = fmt(item["amount"], plan.bill_currency)
            functional_text = sh.amount(func)
            sh.book(f"{item['name']} +{foreign_text} {plan.bill_currency} = {functional_text} {ctx.currency}")
        foreign_total = fmt(plan.total, plan.bill_currency)
        functional_total = sh.amount(plan.functional_total or Decimal(0))
        sh.book(f"{plan.payable['name']} ({plan.supplier['name']}) "
                f"+{foreign_total} {plan.bill_currency} = {functional_total} {ctx.currency}")
        if plan.exchange is not None:
            remainder = sum((func or Decimal(0) for _, func in plan.bases), Decimal(0)) + sum(
                plan.tax_functionals, Decimal(0)) - (plan.functional_total or Decimal(0))
            if remainder != 0:
                if remainder > 0:
                    sh.book(f"{plan.exchange['name']} ({plan.exchange['number']}) +{sh.amount(remainder)}")
                else:
                    sh.book(f"{plan.exchange['name']} ({plan.exchange['number']}) +{sh.amount(-remainder)}")
    sh.title("Submit a draft supplier bill")
    card = sh.card()
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": plan.read_set},
                                      sort_keys=True).encode()).hexdigest()
    return Preview(card, token)


def read_set_submit(ctx: Ctx, inp: SubmitBillInput) -> list[tuple[str, str]]:
    bill = find_bill(ctx, inp.bill, ("draft",))
    lines = check_draft(ctx, bill)
    return _submit_plan(ctx, bill, lines).read_set


def _submit_result(ctx: Ctx, number: str, supplier_name: str, total: Decimal, due,
                 bill_currency: str | None = None, functional_total: Decimal | None = None) -> Result:
    sh = Shown(ctx.currency)
    ccy = bill_currency or ctx.currency
    if ccy == ctx.currency:
        total_text = f"{sh.amount(total, 'total', number)} {ctx.currency}"
    else:
        foreign_text = fmt(total, ccy)
        functional_text = sh.amount(functional_total if functional_total is not None else total,
                                    "total", number)
        total_text = f"{foreign_text} {ccy} = {functional_text} {ctx.currency}"
    text = f"Submitted bill {number} for {supplier_name}: {total_text}, due {due:%d %b %Y}."
    return Result(text, {"number": number, "total": str(total)}, [total_text], sh.amounts)


def submit_draft(ctx: Ctx, bill_id: str, operation_key: str | None) -> dict:
    """Submit a draft under the chain-head lock: re-read the draft and its lines,
    open its payable item, post it, then set it submitted, refused if the row changed."""
    ledger.lock_chain(ctx)
    row = ctx.conn.execute(ledger.for_update(ctx, select(t.purchase_bill).where(
        t.purchase_bill.c.company_id == ctx.company_id,
        t.purchase_bill.c.id == bill_id))).mappings().first()
    if row is None:
        raise Refusal("That bill does not exist in this company.", "bill_unknown")
    bill = dict(row)
    lines = check_draft(ctx, bill)
    plan = _submit_plan(ctx, bill, lines)
    home = plan.bill_currency == ctx.currency
    if home:
        actual = payables.open_item(ctx, supplier_id=bill["supplier_id"], source_type=VOUCHER,
                                    source_id=bill["id"], source_number=bill["number"],
                                    posting_date=bill["bill_date"], amount=plan.total,
                                    due_date=bill["due_date"])
        expected = plan.posting[-1]
        if (actual.account_id, actual.debit, actual.credit, actual.party_id) != (
                expected.account_id, expected.debit, expected.credit, expected.party_id):
            raise Refusal("The bill's payable changed; nothing was saved. Ask for a fresh card.", "stale")
    else:
        actual = payables.open_item(ctx, supplier_id=bill["supplier_id"], source_type=VOUCHER,
                                    source_id=bill["id"], source_number=bill["number"],
                                    posting_date=bill["bill_date"], amount=plan.total,
                                    due_date=bill["due_date"], currency=plan.bill_currency,
                                    rate=plan.rate, functional_currency=ctx.currency,
                                    functional_amount=plan.functional_total,
                                    functional_outstanding=plan.functional_total)
        expected = next(ln for ln in plan.posting
                        if ln.party_id is not None and ln.credit and ln.currency == plan.bill_currency)
        if (actual.account_id, actual.debit, actual.credit, actual.party_id, actual.currency,
                actual.rate, actual.functional_debit, actual.functional_credit) != (
                expected.account_id, expected.debit, expected.credit, expected.party_id, expected.currency,
                expected.rate, expected.functional_debit, expected.functional_credit):
            raise Refusal("The bill's payable changed; nothing was saved. Ask for a fresh card.", "stale")
    posted = ledger.post(ctx, bill["bill_date"], VOUCHER, bill["id"], plan.posting)
    res = ctx.conn.execute(t.purchase_bill.update().where(
        t.purchase_bill.c.id == bill["id"], t.purchase_bill.c.status == "draft",
        t.purchase_bill.c.total == bill["total"]).values(
        status="submitted", submit_operation_key=operation_key))
    if res.rowcount != 1:
        raise Refusal("That bill changed while it was being submitted; try again.", "conflict")
    audit(ctx, "submit_bill", "purchase_bill", bill["id"],
          detail={"number": bill["number"], "total": str(bill["total"])})
    return {"bill": bill, "posting": posted, "supplier": plan.supplier}


def commit_submit(ctx: Ctx, inp: SubmitBillInput, key: str) -> Result:
    bill = find_bill(ctx, inp.bill, ("draft",))
    out = submit_draft(ctx, bill["id"], key)
    stored = out["bill"]
    ccy = stored.get("currency") or ctx.currency
    return _submit_result(ctx, stored["number"], out["supplier"]["name"], stored["total"], stored["due_date"],
                          ccy, stored.get("functional_total"))


def submit_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(t.purchase_bill).where(
        t.purchase_bill.c.submit_operation_key == key)).mappings().first()
    if row is None:
        return None
    row = dict(row)
    supplier = ctx.conn.execute(select(m.party.c.name).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == row["supplier_id"])).scalar_one_or_none()
    name = supplier or row["supplier_id"]
    ccy = row.get("currency") or ctx.currency
    return _submit_result(ctx, row["number"], name, row["total"], row["due_date"],
                          ccy, row.get("functional_total"))


def preview(ctx: Ctx, inp: SubmitBillInput) -> Preview:
    return preview_submit(ctx, inp)


def read_set(ctx: Ctx, inp: SubmitBillInput) -> list[tuple[str, str]]:
    return read_set_submit(ctx, inp)


def commit(ctx: Ctx, inp: SubmitBillInput, key: str) -> Result:
    return commit_submit(ctx, inp, key)


CONTRACT = WriteContract(NAME, "purchases", "write",
    "Submit a draft supplier bill by its number, so it posts to the books.",
    SubmitBillInput, preview=preview, commit=commit, read_set=read_set,
    find_by_operation_key=submit_by_key,
    moves_money=True, amounts=("total",), planned=None)

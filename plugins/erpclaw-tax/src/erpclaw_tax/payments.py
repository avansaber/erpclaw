"""Tax payments: pay the office, record a refund, reverse a mistaken one.

There is no pay-tax document; all three pay through a plain two-line move
between bank and the tax account, the refund as its mirror: a payment debits the
tax liability and credits the bank, a refund mirrors it, and a reversal
mirrors the original through the ledger's own reverse. Payments post on the
existing posting table (voucher type ``tax_payment``); there is no document
table, so the voucher id is the payment number itself.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.masters import match_noted, normalise_name
from erpclaw_core.money import MoneyError, quantize, to_amount, to_decimal
from erpclaw_core.numbering import next_number

from .rates import ACCOUNT_PREFIX, _committed, _company_rates, _latest_versions
from .report import owed_by_tax

VOUCHER = "tax_payment"

Kind = Literal["payment", "refund"]


def _no_float(v):
    """Refuse floats and bools before Pydantic could coerce them to Decimal."""
    if isinstance(v, (float, bool)):
        raise ValueError("amounts and quantities must be exact (text or integer), never floating point")
    return v


Exact = Annotated[Decimal, BeforeValidator(_no_float)]


def _money(sh: Shown, v: Decimal, what: str | None = None, of: str | None = None) -> str:
    return f"{sh.amount(v, what, of)} {sh.currency}"


def _match_tax(ctx: Ctx, said: str) -> tuple[dict, list[dict]]:
    """The latest-start version of the named tax, with every version of it."""
    rows = _company_rates(ctx)
    matched = match_noted(ctx, _latest_versions(rows), said, "tax")
    versions = [r for r in rows if r["name"].casefold() == matched["name"].casefold()]
    return matched, versions


def _bank(ctx: Ctx, said: str | None, kind: str) -> dict:
    """The account the money left (a payment) or went into (a refund): a named account first, whatever the number
    of bank accounts; otherwise the one bank account. The sales bank-account
    rule, copied (a plugin never imports another plugin's package): every one
    of its refusals is ``tax_account_unknown`` with the same text."""
    rows = [dict(r) for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id)).mappings()]
    eligible = sorted((a for a in rows if a["account_type"] == "bank" and not a["is_group"] and not a["frozen"]),
                      key=lambda a: a["number"])
    label = [f"{a['number']} {a['name']}" for a in eligible]
    if said:
        wanted = normalise_name(said)
        hit = [a for a in rows if a["number"] == said.strip() or normalise_name(a["name"]) == wanted
               or normalise_name(f"{a['number']} {a['name']}") == wanted]
        if len(hit) == 1:
            a = hit[0]
            if a["is_group"]:
                raise Refusal(f"{a['number']} {a['name']} is a group account.", "tax_account_unknown")
            if a["account_type"] != "bank":
                raise Refusal(f"{a['number']} {a['name']} is not a bank account.", "tax_account_unknown")
            if a["frozen"]:
                raise Refusal(f"{a['number']} {a['name']} is frozen.", "tax_account_unknown")
            return a
        raise Refusal(f"I can't find a bank account called '{said}'. "
                      + (f"The bank accounts are: {', '.join(label)}." if label else ""),
                      "tax_account_unknown", options=label, field="account",
                      choices=[{"label": lb, "ref": {"account": a["number"]}} for lb, a in zip(label, eligible)])
    if not eligible:
        raise Refusal(f"{ctx.company_name} has no bank account to record it in.", "tax_account_unknown")
    if len(eligible) > 1:
        way = "come from" if kind == "payment" else "go into"
        raise Refusal(f"Which account did the money {way}: {', '.join(label)}?", "tax_account_unknown",
                      options=label, field="account",
                      choices=[{"label": lb, "ref": {"account": a["number"]}} for lb, a in zip(label, eligible)])
    return eligible[0]


def _payment_amount(ctx: Ctx, value) -> Decimal:
    """More than zero, exact at the currency's scale."""
    try:
        amount = to_amount(value, ctx.currency)
    except MoneyError:
        raise Refusal("The amount is a positive exact number.", "tax_payment_bad_amount") from None
    if amount <= 0:
        raise Refusal("The amount is a positive exact number.", "tax_payment_bad_amount")
    return amount


def _owed_now(ctx: Ctx, name: str) -> Decimal:
    """What is owed for one tax today: the balance of its account, through the shared servicing query."""
    for p in owed_by_tax(ctx, None, ctx.today):
        if p.name == name:
            return p.at_end
    return quantize(Decimal(0), ctx.currency)


def _liability(ctx: Ctx, account_id: str) -> dict:
    return dict(ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.id == account_id)).mappings().one())


# ---------- record_tax_payment / record_tax_refund ----------

@dataclass
class TaxPaymentPlan:
    """Everything a payment or refund will write, worked out once from the
    books: the card shows it, the read set names its rows, and the commit
    writes exactly it (recomputed under the commit's locks)."""

    kind: str  # "payment" | "refund"
    tax: dict  # the latest-start version
    versions: list[dict]
    liability: dict
    bank: dict
    amount: Decimal
    when: date
    reference: str | None
    agency: str | None
    owed_before: Decimal
    owed_after: Decimal

    def posting_lines(self) -> list:
        if self.kind == "payment":
            return [ledger.Line(self.liability["id"], debit=self.amount),
                    ledger.Line(self.bank["id"], credit=self.amount)]
        return [ledger.Line(self.bank["id"], debit=self.amount),
                ledger.Line(self.liability["id"], credit=self.amount)]


def _plan_record(ctx: Ctx, kind: str, said_tax: str, value, when: date,
                 said_account: str | None, reference: str | None,
                 agency: str | None) -> TaxPaymentPlan:
    matched, versions = _match_tax(ctx, said_tax)
    amount = _payment_amount(ctx, value)
    if when > ctx.today:
        word = "payment" if kind == "payment" else "refund"
        raise Refusal(f"A tax {word} can't be dated in the future.", "future_date")
    bank = _bank(ctx, said_account, kind)
    liability = _liability(ctx, matched["liability_account_id"])
    owed_before = _owed_now(ctx, matched["name"])
    owed_after = owed_before - amount if kind == "payment" else owed_before + amount
    plan = TaxPaymentPlan(kind, matched, versions, liability, bank, amount, when, reference, agency,
                          owed_before, owed_after)
    ledger.check_post(ctx, when, VOUCHER, None, plan.posting_lines())  # no card for a refused posting
    return plan


def _memo(kind: str, name: str, reference: str | None) -> str:
    head = "Tax payment" if kind == "payment" else "Tax refund"
    return head + f" {name}" + (f" {reference}" if reference else "")


class RecordTaxPayment(Input):
    tax: str = Field(min_length=1, max_length=60, description="The tax name as the owner said it.")
    amount: Exact = Field(description="Amount paid, exactly as the owner said.")
    date: dt.date | None = Field(default=None, description="The date paid, only if the owner said one (ISO).")
    account: str | None = Field(
        default=None, max_length=200,
        description="The bank account the money left, only if the owner named one.")
    reference: str | None = Field(default=None, max_length=140, description="A reference the owner gave.")
    agency: str | None = Field(default=None, max_length=120, description="The tax office name, only if said.")


class RecordTaxRefund(Input):
    tax: str = Field(min_length=1, max_length=60, description="The tax name as the owner said it.")
    amount: Exact = Field(description="Amount refunded, exactly as the owner said.")
    date: dt.date | None = Field(default=None, description="The date refunded, only if the owner said one (ISO).")
    account: str | None = Field(
        default=None, max_length=200,
        description="The bank account the money arrived in, only if the owner named one.")
    reference: str | None = Field(default=None, max_length=140, description="A reference the owner gave.")
    agency: str | None = Field(default=None, max_length=120, description="The tax office name, only if said.")


def _preview_record(ctx: Ctx, inp: RecordTaxPayment | RecordTaxRefund, kind: Kind) -> Preview:
    plan = _plan_record(ctx, kind, inp.tax, inp.amount, inp.date or ctx.today, inp.account, inp.reference,
                        inp.agency)
    name, sh = plan.tax["name"], Shown(ctx.currency)
    sh.line("Tax", name)
    sh.line("Amount paid" if kind == "payment" else "Amount refunded", _money(sh, plan.amount))
    sh.line("Date", f"{plan.when:%d %b %Y}")
    sh.line("Account", f"{plan.bank['number']} {plan.bank['name']}")
    if plan.reference:
        sh.line("Reference", plan.reference)
    if plan.agency:
        sh.line("Agency", plan.agency)
    sh.line("Owed before", _money(sh, plan.owed_before))
    sh.line("Owed after", _money(sh, plan.owed_after))
    if inp.account is None:
        label = f"{plan.bank['number']} {plan.bank['name']}"
        sh.filled("account", label, "only_one",
                  f"{label}: you did not name an account, and it is the only bank account.")
    if inp.date is None:
        iso = plan.when.isoformat()
        sh.filled("date", iso, "today",
                  f"{iso}: you did not send date, so today is used.")
    if kind == "payment":
        sh.book(f"{ACCOUNT_PREFIX}{name} \u2212{sh.amount(plan.amount)}")
        sh.book(f"{plan.bank['name']} \u2212{sh.amount(plan.amount)}")
    else:
        sh.book(f"{plan.bank['name']} +{sh.amount(plan.amount)}")
        sh.book(f"{ACCOUNT_PREFIX}{name} +{sh.amount(plan.amount)}")
    if kind == "payment" and plan.owed_after < 0:
        sh.warning(f"This leaves a credit of {sh.amount(-plan.owed_after)} with the office.")
    sh.title("Record a tax payment" if kind == "payment" else "Record a tax refund")
    return Preview(sh.card(), state_token(kind, plan.tax["id"], plan.amount, plan.when, plan.bank["id"],
                                          plan.owed_before, plan.reference, plan.agency),
                   needs=ApprovalNeeds(amount=plan.amount))


def preview_record_tax_payment(ctx: Ctx, inp: RecordTaxPayment) -> Preview:
    return _preview_record(ctx, inp, "payment")


def preview_record_tax_refund(ctx: Ctx, inp: RecordTaxRefund) -> Preview:
    return _preview_record(ctx, inp, "refund")


def _read_set_record(ctx: Ctx, inp: RecordTaxPayment | RecordTaxRefund, kind: Kind) -> list[tuple[str, str]]:
    plan = _plan_record(ctx, kind, inp.tax, inp.amount, inp.date or ctx.today, inp.account, inp.reference,
                        inp.agency)
    return [("company", ctx.company_id),
            ("fiscal_period", ledger.find_period(ctx, plan.when)["id"]),
            *(("tax_rate", v["id"]) for v in plan.versions),
            ("account", plan.bank["id"]), ("account", plan.liability["id"])]


def read_set_record_tax_payment(ctx: Ctx, inp: RecordTaxPayment) -> list[tuple[str, str]]:
    return _read_set_record(ctx, inp, "payment")


def read_set_record_tax_refund(ctx: Ctx, inp: RecordTaxRefund) -> list[tuple[str, str]]:
    return _read_set_record(ctx, inp, "refund")


def _record_text(ctx: Ctx, kind: str, number: str, name: str, amount: Decimal,
                 owed_after: Decimal) -> Result:
    """A payment's result from its stored rows: the commit and the read-back say the same."""
    sh = Shown(ctx.currency)
    paid = _money(sh, amount, "amount", number)
    left = _money(sh, owed_after, "outstanding", name)
    word = "payment" if kind == "payment" else "refund"
    return Result(f"Recorded tax {word} {number}: {paid} for {name}. Owed after: {left}.",
                  {"number": number, "amount": str(amount)}, [paid, left], sh.amounts)


def _record(ctx: Ctx, plan: TaxPaymentPlan, key: str | None) -> str:
    """Post the two-line move with its number and memo. The caller holds the
    chain head (a card commit); the number is the voucher id."""
    ledger.lock_chain(ctx)
    if plan.kind == "payment":
        number = next_number(ctx, "TPAY", plan.when)
    else:
        number = next_number(ctx, "TREF", plan.when)
    ledger.post(ctx, plan.when, VOUCHER, number, plan.posting_lines(),
                memo=_memo(plan.kind, plan.tax["name"], plan.reference), operation_key=key)
    audit(ctx, f"record_tax_{plan.kind}", "tax_payment", number,
          detail={"number": number, "tax": plan.tax["name"], "amount": str(plan.amount)})
    return number


def _commit_record(ctx: Ctx, inp: RecordTaxPayment | RecordTaxRefund, kind: Kind, key: str) -> Result:
    plan = _plan_record(ctx, kind, inp.tax, inp.amount, inp.date or ctx.today, inp.account, inp.reference,
                        inp.agency)
    number = _record(ctx, plan, key)
    return _record_text(ctx, kind, number, plan.tax["name"], plan.amount, plan.owed_after)


def commit_record_tax_payment(ctx: Ctx, inp: RecordTaxPayment, key: str) -> Result:
    return _commit_record(ctx, inp, "payment", key)


def commit_record_tax_refund(ctx: Ctx, inp: RecordTaxRefund, key: str) -> Result:
    return _commit_record(ctx, inp, "refund", key)


def record_by_key(ctx: Ctx, key: str) -> Result | None:
    """A payment or refund by its operation key, from its posting (the number
    is the voucher id; the tax comes from the liability line's account)."""
    row = ctx.conn.execute(select(m.posting).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == VOUCHER,
        m.posting.c.operation_key == key)).mappings().first()
    if row is None:
        return None
    posting = dict(row)
    number = posting["voucher_id"]
    kind = "refund" if number.startswith("TREF-") else "payment"
    entries = ctx.conn.execute(select(m.ledger_entry).where(
        m.ledger_entry.c.posting_id == posting["id"]).order_by(m.ledger_entry.c.line_no)).mappings()
    liability_ids = {r["liability_account_id"] for r in _company_rates(ctx)}
    name, amount = None, None
    for entry in entries:
        if entry["account_id"] in liability_ids:
            amount = to_decimal(entry["debit"]) or to_decimal(entry["credit"])
            name = next(r["name"] for r in _company_rates(ctx)
                        if r["liability_account_id"] == entry["account_id"])
    if name is None or amount is None:
        return None
    return _record_text(ctx, kind, number, name, amount, _owed_now(ctx, name))


# ---------- reverse_tax_payment ----------

class ReverseTaxPayment(Input):
    payment: str = Field(
        min_length=1, max_length=30,
        description="The payment or refund number, e.g. TPAY-2026-00001.")
    date: dt.date | None = Field(
        default=None, description="The reversal date, only if the owner said one (ISO).")
    reason: str | None = Field(default=None, min_length=1, max_length=140,
                               description="Why it is reversed, if the person said.")


def _find_tax_posting(ctx: Ctx, said: str) -> dict:
    wanted = said.strip().upper()
    rows = [dict(r) for r in ctx.conn.execute(select(m.posting).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == VOUCHER)).mappings()]
    exact = [r for r in rows if r["voucher_id"].upper() == wanted]
    if exact:
        return exact[0]
    raise Refusal(f"I can't find tax payment '{said}'.", "payment_unknown")


@dataclass
class TaxReversal:
    """A payment reversal, checked before its card: the original posting, its
    mirror lines as the posting service will write them, and what changes."""

    posting: dict
    number: str
    kind: str  # the original's kind: "payment" | "refund"
    tax_name: str
    versions: list[dict]
    liability: dict
    bank: dict
    amount: Decimal
    when: date
    reason: str | None
    mirror: list


def _plan_reverse(ctx: Ctx, said: str, when: date, reason: str | None) -> TaxReversal:
    original = _find_tax_posting(ctx, said)
    number = original["voucher_id"]
    if ctx.conn.execute(select(m.posting.c.id).where(
            m.posting.c.reverses_posting_id == original["id"])).first():
        raise Refusal(f"{number} is already reversed.", "already_reversed")
    if when > ctx.today:
        raise Refusal("A reversal can't be dated in the future.", "future_date")
    mirror = ledger.check_reverse(ctx, original["id"], when)
    entries = [dict(r) for r in ctx.conn.execute(select(m.ledger_entry).where(
        m.ledger_entry.c.posting_id == original["id"]).order_by(m.ledger_entry.c.line_no)).mappings()]
    rates = _company_rates(ctx)
    liability_ids = {r["liability_account_id"] for r in rates}
    tax_line = next(e for e in entries if e["account_id"] in liability_ids)
    bank_line = next(e for e in entries if e["account_id"] not in liability_ids)
    kind = "payment" if to_decimal(tax_line["debit"]) > 0 else "refund"
    amount = to_decimal(tax_line["debit"]) or to_decimal(tax_line["credit"])
    tax_name = next(r["name"] for r in rates if r["liability_account_id"] == tax_line["account_id"])
    versions = [r for r in rates if r["name"].casefold() == tax_name.casefold()]
    return TaxReversal(original, number, kind, tax_name, versions, _liability(ctx, tax_line["account_id"]),
                       _liability(ctx, bank_line["account_id"]), amount, when, reason, mirror)


def preview_reverse_tax_payment(ctx: Ctx, inp: ReverseTaxPayment) -> Preview:
    plan = _plan_reverse(ctx, inp.payment, inp.date or ctx.today, inp.reason)
    sh = Shown(ctx.currency)
    sh.line("Payment", plan.number)
    sh.line("Tax", plan.tax_name)
    sh.line("Amount", _money(sh, plan.amount))
    sh.line("Dated", f"{plan.posting['posting_date']:%d %b %Y}")
    sh.line("Reversal date", f"{plan.when:%d %b %Y}")
    if plan.reason:
        sh.line("Reason", plan.reason)
    if inp.date is None:
        iso = plan.when.isoformat()
        sh.filled("date", iso, "today",
                  f"{iso}: you did not send date, so today is used.")
    if plan.kind == "payment":  # the mirror of the payment's books: the money comes back
        sh.book(f"{plan.bank['name']} +{sh.amount(plan.amount)}")
        sh.book(f"{ACCOUNT_PREFIX}{plan.tax_name} +{sh.amount(plan.amount)}")
    else:  # the mirror of the refund's books: the money goes out again
        sh.book(f"{ACCOUNT_PREFIX}{plan.tax_name} \u2212{sh.amount(plan.amount)}")
        sh.book(f"{plan.bank['name']} \u2212{sh.amount(plan.amount)}")
    sh.title("Reverse a tax payment")
    return Preview(sh.card(), state_token("reverse", plan.posting["id"], plan.when, plan.reason),
                   needs=ApprovalNeeds(amount=plan.amount))


def read_set_reverse_tax_payment(ctx: Ctx, inp: ReverseTaxPayment) -> list[tuple[str, str]]:
    plan = _plan_reverse(ctx, inp.payment, inp.date or ctx.today, inp.reason)
    return [("company", ctx.company_id),
            ("fiscal_period", ledger.find_period(ctx, plan.when)["id"]),
            *(("tax_rate", v["id"]) for v in plan.versions),
            ("account", plan.bank["id"]), ("account", plan.liability["id"]),
            ("posting", plan.posting["id"])]


def _reverse_text(ctx: Ctx, number: str, amount: Decimal, when: date) -> Result:
    sh = Shown(ctx.currency)
    value = _money(sh, amount, "amount", number)
    return Result(f"Reversed {number} ({value}) on {when:%d %b %Y}.", {"number": number}, [value],
                  sh.amounts)


def commit_reverse_tax_payment(ctx: Ctx, inp: ReverseTaxPayment, key: str) -> Result:
    plan = _plan_reverse(ctx, inp.payment, inp.date or ctx.today, inp.reason)
    ledger.lock_chain(ctx)
    ledger.reverse(ctx, plan.posting["id"], plan.when)
    # Inside an approved reversal, unlink the voucher so its bank lines can be matched again.
    # With the bank app off, the reversal continues and skips unlinking.
    from erpclaw_core.approvals import committing
    from erpclaw_core.plugins import call_service, is_enabled
    if is_enabled(ctx.conn, "bank") and committing(ctx) is not None:
        try:
            call_service(ctx, "tax", "bank.unlink_voucher", {
                "voucher_type": VOUCHER, "voucher_id": plan.number, "number": plan.number})
        except Refusal as exc:
            if exc.code != "plugin_not_enabled":
                raise
    audit(ctx, "reverse_tax_payment", "tax_payment", plan.number,
          detail={"number": plan.number, "reason": inp.reason or ""})
    return _reverse_text(ctx, plan.number, plan.amount, plan.when)


def reverse_by_key(ctx: Ctx, key: str) -> Result | None:
    """A reversal by its operation key, from its outcome row (a reversal
    posting carries no key of its own)."""
    return _committed(ctx, key)


# ---------- contracts ----------

CONTRACTS = [
    WriteContract(
        "record_tax_payment", "tax", "write",
        "Record a payment to the tax office for a tax.",
        RecordTaxPayment, preview=preview_record_tax_payment, commit=commit_record_tax_payment,
        find_by_operation_key=record_by_key, read_set=read_set_record_tax_payment,
        amounts=("amount", "outstanding"), moves_money=True, policy_class="money_out"),
    WriteContract(
        "record_tax_refund", "tax", "write",
        "Record a refund from the tax office for a tax.",
        RecordTaxRefund, preview=preview_record_tax_refund, commit=commit_record_tax_refund,
        find_by_operation_key=record_by_key, read_set=read_set_record_tax_refund,
        amounts=("amount", "outstanding"), moves_money=True, policy_class="routine"),
    WriteContract(
        "reverse_tax_payment", "tax", "write",
        "Reverse a tax payment or refund that was recorded by mistake.",
        ReverseTaxPayment, preview=preview_reverse_tax_payment, commit=commit_reverse_tax_payment,
        find_by_operation_key=reverse_by_key, read_set=read_set_reverse_tax_payment,
        amounts=("amount",), moves_money=True, policy_class="ask"),
]

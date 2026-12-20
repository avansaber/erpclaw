"""Record a staged card refund of an invoice whose payment the owner recorded by hand.

The provider check stages the refund, but no paid result of its charge ever posts, so the results card
cannot post it. This card records it once, against the payment the owner recorded, out of the account that
payment went into, through the same sales refund service the results card uses: the payment's own credit
when the refund fits it, else the payment is reversed so the invoice owes its share again, and the rest is
recorded as a new payment into the same account. The staged row is then marked posted, so it never posts
again from the staged results. A refund of the same payment and amount the owner already recorded by hand is
named on a "Possible repeat" line: it may be this one, recorded twice. The card still records it when approved.
"""
from __future__ import annotations

from pydantic import Field

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.money import to_decimal
from erpclaw_core.plugins import call_service

from . import results as r
from .links import issued_number
from .staged import staged

NAME = "record_hand_paid_refund"
_STATUS_WORDS = {"submitted": "open", "partly_paid": "partly paid", "paid": "paid"}


class RecordHandPaidRefund(Input):
    invoice: str = Field(max_length=40, description="The invoice number the provider's refund is for.")
    refund: str | None = Field(
        default=None, max_length=200,
        description=("The provider's refund id, such as re_123. Needed when the invoice has two or more "
                     "staged refunds."))
    payment: str | None = Field(
        default=None, max_length=40,
        description=("The payment number the refund comes off. Needed when two or more payments stand on "
                     "the invoice."))

    def takes_no_date(self, ctx: Ctx) -> bool:
        """The refund uses the day the provider reported, so the card takes no date."""
        return True


class _Plan:
    """The staged refund, the payment it comes off, and what the refund service previews for it."""

    def __init__(self, invoice: str, finding: dict, payment: dict, account: dict, fields: dict, out: dict,
                 repeats: list[dict]):
        self.invoice = invoice
        self.finding = finding
        self.payment = payment
        self.account = account
        self.fields = fields
        self.out = out
        self.amount = r._scaled(finding["amount"], finding["currency"])
        self.repeats = repeats  # the hand refunds of the same payment and amount it may repeat

    @property
    def lines(self) -> list[r.BookLine]:
        return r._book_lines(self.out)


def _invoice_state(ctx: Ctx, invoice: str) -> dict:
    try:
        return call_service(ctx, r.CALLER, r.INVOICE_STATE, {"number": invoice})
    except Refusal as exc:
        if exc.code != "invoice_unknown":
            raise
        raise Refusal(f"I can't find invoice {invoice}.", "invoice_unknown", field="invoice") from None


def _staged_refunds(ctx: Ctx, invoice: str, said: str | None) -> list[dict]:
    """The staged refunds this card may record: of the invoice, or the named one of the invoice or of no
    invoice, each with no paid result of its charge (that one posts from the staged results)."""
    rows = [row for row in staged(ctx) if row["kind"] == "refund" and not r._paid_result(ctx, row)]
    if said is not None and said.strip():
        want = said.strip()
        return [row for row in rows if row["object_id"] == want and r._invoice_of(row) in (invoice, "")]
    return [row for row in rows if r._invoice_of(row) == invoice]


def _the_refund(ctx: Ctx, invoice: str, said: str | None) -> dict:
    rows = _staged_refunds(ctx, invoice, said)
    if not rows:
        if said is not None and said.strip():
            raise Refusal(f"{invoice}: no staged refund {said.strip()} of it is left to record.",
                          "no_staged_refund", field="refund")
        raise Refusal(f"{invoice}: no staged refund of it is left to record.", "no_staged_refund",
                      field="invoice")
    if len(rows) > 1:
        ids = [row["object_id"] for row in rows]
        raise Refusal(f"{invoice} has {len(rows)} staged refunds: {', '.join(ids)}. Which one?",
                      "refund_ambiguous", options=ids, field="refund",
                      choices=[{"label": ref, "ref": {"refund": ref}} for ref in ids])
    return rows[0]


def _the_payment(invoice: str, state: dict, said: str | None) -> dict:
    standing = state.get("payments") or []
    if said is not None and said.strip():
        want = issued_number(said)
        found = [row for row in standing if row["number"] == want]
        if not found:
            numbers = [row["number"] for row in standing]
            raise Refusal(f"Payment {want} does not stand on {invoice}; the payments that do: "
                          f"{', '.join(numbers)}.", "payment_unknown", options=numbers, field="payment",
                          choices=[{"label": n, "ref": {"payment": n}} for n in numbers])
        return found[0]
    if len(standing) > 1:
        numbers = [row["number"] for row in standing]
        raise Refusal(f"{len(standing)} payments stand on {invoice}: {', '.join(numbers)}. "
                      "Which one does the refund come off?", "payment_ambiguous", options=numbers,
                      field="payment", choices=[{"label": n, "ref": {"payment": n}} for n in numbers])
    return standing[0]


def _fields(finding: dict, payment: dict) -> dict:
    """The refund service's input: the provider's amount and day, out of the payment's own account."""
    return {"payment": payment["number"],
            "amount": r._money(r._scaled(finding["amount"], finding["currency"]), finding["currency"]),
            "date": finding["occurred_on"].isoformat(), "account_id": payment["account_id"],
            "method": r.METHOD, "reference": finding["object_id"]}


def _needs_review(payment: dict, invoice: str) -> Refusal:
    number = payment["number"]
    return Refusal(f"{number} paid more than one invoice, or was refunded before, so this card cannot take "
                   f"the refund off it. Reverse {number} with reverse_payment, then record each invoice's "
                   f"payment again with record_payment, one payment per invoice, and record the refund on "
                   f"{invoice}'s payment.", "refund_needs_review")


def _preview_refund(ctx: Ctx, fields: dict, payment: dict, invoice: str) -> dict:
    try:
        return call_service(ctx, r.CALLER, r.SALES_PREVIEW_REFUND, fields)
    except Refusal as exc:
        if exc.code == "refund_needs_review":
            raise _needs_review(payment, invoice) from None
        raise


def _plan(ctx: Ctx, inp: RecordHandPaidRefund) -> _Plan:
    invoice = issued_number(inp.invoice)
    if not invoice:
        raise Refusal("Name the invoice the refund is for.", "invoice_unknown", field="invoice")
    state = _invoice_state(ctx, invoice)
    finding = _the_refund(ctx, invoice, inp.refund)
    if state["status"] in ("cancelled", "draft") or not state.get("payments"):
        raise Refusal(r._closed_words(ctx, finding, "refund", state), "no_standing_payment", field="invoice")
    payment = _the_payment(invoice, state, inp.payment)
    account = r._account(ctx, payment["account_id"])
    fields = _fields(finding, payment)
    out = _preview_refund(ctx, fields, payment, invoice)
    return _Plan(invoice, finding, payment, account, fields, out, r._repeats(ctx, out))


def _read_set(ctx: Ctx, plan: _Plan) -> list[tuple[str, str]]:
    read = [("company", ctx.company_id), ("pay_finding", plan.finding["id"]),
            ("account", plan.account["id"])]
    read += r._read_rows(plan.out)
    return list(dict.fromkeys(read))


def _refund_token(inp: RecordHandPaidRefund, plan: _Plan) -> str:
    finding = plan.finding
    parts = [inp.invoice, inp.refund or "", inp.payment or "", finding["id"], finding["amount"],
             finding["currency"], finding["occurred_on"], finding["object_id"], plan.payment["number"],
             plan.payment["amount"], plan.account["id"], plan.out.get("path"), plan.out.get("status_after"),
             plan.out.get("rest")]
    parts += [r._line_part(line) for line in plan.lines]
    parts += [repeat["number"] for repeat in plan.repeats]
    return state_token(*parts)


def _card(ctx: Ctx, plan: _Plan, token: str) -> Preview:
    finding, payment, out = plan.finding, plan.payment, plan.out
    currency = ctx.currency
    sh = Shown(currency)
    sh.title("Record a refund of a hand-paid invoice")
    account = r._label(plan.account)
    day = finding["occurred_on"]
    sh.line("Refund", f"{r._display(finding['provider'])} refund {finding['object_id']} of "
                      f"{sh.amount(plan.amount)} {finding['currency']} on {plan.invoice}")
    sh.line("Date", f"{day:%d %b %Y}, the day {r._display(finding['provider'])} made the refund")
    sh.line("From payment", f"{payment['number']} ({sh.amount(to_decimal(payment['amount']))} "
                            f"{payment['currency']}), paid into {account}")
    sh.line("Paid out of", account)
    if out.get("path") == "reversal":
        status = _STATUS_WORDS.get(out.get("status_after") or "", out.get("status_after") or "")
        text = f"{payment['number']} is reversed, so {plan.invoice} owes its share again"
        sh.line("Payment reversed", f"{text}, now {status}" if status else text)
        if out.get("rest"):
            sh.line("Recorded again", f"{sh.amount(to_decimal(out['rest']))} {currency} of {payment['number']} "
                                      f"is recorded again as a new payment into {account}")
    else:
        sh.line("From credit", f"The refund comes off {payment['number']}'s credit; {plan.invoice} stays as it is")
    for repeat in plan.repeats:
        text = r._repeat_text(repeat)
        sh.line("Possible repeat", f"{text[0].upper()}{text[1:]}. Record this refund only if it is a second one.")
    for line in plan.lines:
        sh.book(r._book_text(line, currency, sh))
    sh.footer("Nothing else posts.")
    return Preview(sh.card(), token, needs=ApprovalNeeds(amount=plan.amount))


def preview_record(ctx: Ctx, inp: RecordHandPaidRefund) -> Preview:
    plan = _plan(ctx, inp)
    return _card(ctx, plan, _refund_token(inp, plan))


def read_set_record(ctx: Ctx, inp: RecordHandPaidRefund) -> list[tuple[str, str]]:
    return _read_set(ctx, _plan(ctx, inp))


def commit_record(ctx: Ctx, inp: RecordHandPaidRefund, key: str) -> Result:
    plan = _plan(ctx, inp)
    try:
        out = call_service(ctx, r.CALLER, r.SALES_MAKE_REFUND, plan.fields)
    except Refusal as exc:
        if exc.code == "refund_needs_review":
            raise _needs_review(plan.payment, plan.invoice) from None
        raise
    ref = out.get("refund_number") or out.get("reversed") or ""
    r._mark_posted(ctx, plan.finding, ref)
    sh = Shown(ctx.currency)
    finding = plan.finding
    shown = f"{sh.amount(plan.amount, 'refund', plan.invoice)} {finding['currency']}"
    text = f"Recorded refund {finding['object_id']} of {shown} on {plan.invoice}"
    if out.get("reversed"):
        text += f": {out['reversed']} is reversed"
        if out.get("new_payment"):
            text += f" and {out['new_payment']} records the rest"
        status = _STATUS_WORDS.get(out.get("invoice_status") or "", out.get("invoice_status") or "")
        if status:
            text += f"; {plan.invoice} is now {status}"
    else:
        text += f", from {plan.payment['number']}'s credit"
    data = {"invoice": plan.invoice, "refund": finding["object_id"], "payment": plan.payment["number"],
            "account": plan.account["number"], "posted_ref": ref}
    for name in ("refund_number", "reversed", "new_payment", "invoice_status"):
        if out.get(name):
            data[name] = out[name]
    return Result(text + ".", data, [shown], sh.amounts)


CONTRACT = WriteContract(
    NAME, r.CALLER, "write",
    ("Record a staged card refund of an invoice whose payment was recorded by hand: it comes off that "
     "payment, out of the account the payment went into."),
    RecordHandPaidRefund, preview=preview_record, commit=commit_record, read_set=read_set_record,
    find_by_operation_key=r.results_by_key, moves_money=True, policy_class="money_out", amounts=("refund",),
    no_date_reason={"en": "The refund uses the date the provider reported."})

CONTRACTS = [CONTRACT]
DECLARES: dict = {
    "tool_areas": {NAME: ToolPlace(area="payments", place=45)},
    "approval_amounts": [NAME],
}

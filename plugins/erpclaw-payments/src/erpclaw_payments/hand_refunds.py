"""Record a staged card refund of an invoice whose payment the owner recorded by hand.

The provider check stages the refund, but no paid result of its charge ever posts, so the results card
cannot post it. This card records it once, against the payment the owner recorded, out of the account that
payment went into, through the same sales refund service the results card uses: the payment's own credit
first, then the invoice, which owes that part again. The payment itself stays as it is. The staged row is
then marked posted, so it never posts again from the staged results. A refund of the same payment and amount the owner already recorded by hand is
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
_STATUS_WORDS = {"submitted": "open", "partly_paid": "partly paid", "paid": "paid", "credited": "credited"}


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
    paid = state.get("payments") or []
    standing = [row for row in paid if to_decimal(row.get("left", "1")) > 0]  # a payment with nothing left is not offered
    if said is not None and said.strip():
        want = issued_number(said)
        found = [row for row in paid if row["number"] == want]
        if not found:
            numbers = [row["number"] for row in paid]
            raise Refusal(f"Payment {want} does not stand on {invoice}; the payments that do: "
                          f"{', '.join(numbers)}.", "payment_unknown", options=numbers, field="payment",
                          choices=[{"label": n, "ref": {"payment": n}} for n in numbers])
        return found[0]
    if not standing:
        numbers = ", ".join(row["number"] for row in paid)
        raise Refusal(f"No payment of {invoice} has anything left to give back: all of {numbers} went back "
                      "already.",
                      "refund_exceeds_payment", field="payment")
    if len(standing) > 1:
        numbers = [row["number"] for row in standing]
        raise Refusal(f"{len(standing)} payments stand on {invoice}: {', '.join(numbers)}. "
                      "Which one does the refund come off?", "payment_ambiguous", options=numbers,
                      field="payment", choices=[{"label": n, "ref": {"payment": n}} for n in numbers])
    return standing[0]


def _fields(finding: dict, payment: dict, invoice: str) -> dict:
    """The refund service's input: the provider's amount and day, out of the payment's own account, for the
    invoice the provider's refund names."""
    return {"payment": payment["number"],
            "amount": r._money(r._scaled(finding["amount"], finding["currency"]), finding["currency"]),
            "date": finding["occurred_on"].isoformat(), "account_id": payment["account_id"],
            "method": r.METHOD, "reference": finding["object_id"], "invoice": invoice}


def _before_payment(finding: dict, payment: dict, exc: Refusal) -> Refusal:
    """The provider gives the day of a refund: when it is before the payment's own day, the payment's day is the
    one that is wrong, and the way on is to record the payment again with its true day."""
    return Refusal(r.before_payment_words(exc, finding["occurred_on"]), exc.code, next_action="reverse_payment")


def _preview_refund(ctx: Ctx, fields: dict, finding: dict, payment: dict) -> dict:
    try:
        return call_service(ctx, r.CALLER, r.SALES_PREVIEW_REFUND, fields)
    except Refusal as exc:
        if exc.code == "refund_before_payment":
            raise _before_payment(finding, payment, exc) from None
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
    fields = _fields(finding, payment, invoice)
    out = _preview_refund(ctx, fields, finding, payment)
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
             plan.out.get("owes_after")]
    parts += [(row.get("invoice") or "", row["amount"]) for row in plan.out.get("rows") or []]
    parts += [r._line_part(line) for line in plan.lines]
    parts += [repeat["number"] for repeat in plan.repeats]
    return state_token(*parts)


def _effect_words(sh: Shown, out: dict, payment: str, invoice: str) -> str:
    """What the refund does: the part off the payment's credit, the part off each invoice, and what each invoice
    owes again. The payment itself stays as it is."""
    rows = out.get("rows") or []
    ahead = [row for row in rows if not row.get("invoice")]
    on = [row for row in rows if row.get("invoice")]
    if not on:
        return f"The refund comes off {payment}'s credit; {invoice} stays as it is."
    parts = [f"{sh.amount(to_decimal(row['amount']))} comes off {payment}'s credit" for row in ahead]
    if parts:
        parts += [f"{sh.amount(to_decimal(row['amount']))} off {row['invoice']}" for row in on]
        text = ", ".join(parts) + ". "
    else:
        text = ""
    return text + " ".join(f"{row['invoice']} owes {sh.amount(to_decimal(row['owes_after']))} again." for row in on)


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
    sh.line("Effect", _effect_words(sh, out, payment["number"], plan.invoice))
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
        if exc.code == "refund_before_payment":
            raise _before_payment(plan.finding, plan.payment, exc) from None
        raise
    ref = out.get("refund_number") or ""
    r._mark_posted(ctx, plan.finding, ref)
    sh = Shown(ctx.currency)
    finding = plan.finding
    shown = f"{sh.amount(plan.amount, 'refund', plan.invoice)} {finding['currency']}"
    text = f"Recorded refund {finding['object_id']} of {shown} on {plan.invoice}"
    if out.get("invoice"):
        status = _STATUS_WORDS.get(out.get("invoice_status") or "", out.get("invoice_status") or "")
        owes = sh.amount(to_decimal(out["owes_after"]), "outstanding", out["invoice"])
        text += f". {out['invoice']} owes {owes}" + (f", {status}" if status else "")
    else:
        text += f", from {plan.payment['number']}'s credit"
    data = {"invoice": plan.invoice, "refund": finding["object_id"], "payment": plan.payment["number"],
            "account": plan.account["number"], "posted_ref": ref}
    for name in ("refund_number", "owes_after", "invoice_status"):
        if out.get(name):
            data[name] = out[name]
    return Result(text + ".", data, [shown], sh.amounts)


CONTRACT = WriteContract(
    NAME, r.CALLER, "write",
    ("Record a staged card refund of an invoice whose payment was recorded by hand: it comes off that "
     "payment, out of the account the payment went into."),
    RecordHandPaidRefund, preview=preview_record, commit=commit_record, read_set=read_set_record,
    find_by_operation_key=r.results_by_key, moves_money=True, policy_class="money_out", amounts=("refund", "outstanding"),
    no_date_reason={"en": "The refund uses the date the provider reported."})

CONTRACTS = [CONTRACT]
DECLARES: dict = {
    "tool_areas": {NAME: ToolPlace(area="payments", place=45)},
    "approval_amounts": [NAME],
}

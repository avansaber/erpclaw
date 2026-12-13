"""Close a staged card refund of a payment these books never held, or a result the check held.

The provider check stages every refund that succeeded, also one of a charge no paid result of these books
names: either a card payment the owner recorded by hand, which `record_hand_paid_refund` records, or a card
payment these books never held, such as one taken outside ERPClaw, which has nothing to record. This card
closes such a row: it leaves the staged results and the daily line, and a later check that reads the refund
again stages nothing, since the row is found by its provider id. It posts nothing.

It also closes a result the check held (`held`): an object the books cannot take as it is, or a fee in a third
currency. Such a row never posts; the owner records it by hand, then closes it here, and it leaves the results
card, the list and the daily line. A later check never takes it again.
"""
from __future__ import annotations

from pydantic import Field

from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract
from erpclaw_core.declarations import ToolPlace

from . import held as kept
from . import results as r
from . import tables as t
from .staged import held_text, paid_charges, staged, to_record_by_hand

NAME = r.CLOSE_TOOL


class CloseProviderResult(Input):
    refund: str | None = Field(
        default=None, max_length=200,
        description=("The provider's refund id, such as re_123, of a staged card refund of a payment these "
                     "books never held."))
    held: str | None = Field(
        default=None, max_length=200,
        description=("The provider's id of a held result, such as cs_123, that its words name: a payment, refund, "
                     "dispute, payout or fee the check held, which the owner recorded by hand. Give this or "
                     "refund, not both."))

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Closing posts nothing, so the card takes no date."""
        return True


def _the_held(ctx: Ctx, inp: CloseProviderResult) -> list[dict] | None:
    """The held rows the card closes, named by their provider id; None when the card closes a refund."""
    if inp.held is None:
        if inp.refund is None:
            raise Refusal("Name the provider's refund id, such as re_123, or the id of a held result.",
                          "no_staged_refund", field="refund")
        return None
    if inp.refund is not None:
        raise Refusal("Name one: the refund or the held result.", "close_one", field="held")
    want = inp.held.strip()
    rows = [row for row in kept.waiting(ctx) if row["object"] == want] if want else []
    if not rows:
        raise Refusal(f"No held result {want} is left to close." if want else
                      "Name the provider's id of the held result, such as cs_123.", "no_held_result", field="held")
    return rows


def _the_refund(ctx: Ctx, inp: CloseProviderResult) -> dict:
    """The staged refund the card closes: named by its provider id, with no invoice and no paid result of its
    charge. Any other staged refund is refused with the tool that takes it."""
    want = (inp.refund or "").strip()
    rows = [row for row in staged(ctx) if row["kind"] == "refund" and row["object_id"] == want] if want else []
    if not rows:
        raise Refusal(f"No staged refund {want} is left to close." if want else
                      "Name the provider's refund id, such as re_123.", "no_staged_refund", field="refund")
    row = rows[0]
    if to_record_by_hand(row, paid_charges(ctx)):
        return row
    invoice = r._invoice_of(row)
    if r._paid_result(ctx, row):
        said = f"Refund {want} is of a card payment in the staged results, so post_provider_results posts it."
    else:
        said = (f"Refund {want} is for invoice {invoice}: post_provider_results says whether it waits for its "
                f"payment or is recorded with {r.HAND_REFUND_TOOL}.")
    raise Refusal(f"{said} Only a refund of a payment these books never held is closed.", "refund_has_payment",
                  field="refund")


def _amount(row: dict) -> str:
    return r._text(r._scaled(row["amount"], row["currency"]), row["currency"])


def _token(row: dict) -> str:
    return r._hash([row["id"], row["provider"], row["object_id"], row["charge_id"] or "", row["state"],
                    row["amount"], row["currency"], row["occurred_on"], row["invoice_number"] or ""])


def _held_token(rows: list[dict]) -> str:
    return r._hash([part for row in rows for part in (row["row_id"], row["provider"], row["object"],
                                                       row["state"], row["words"])])


def _preview_held(ctx: Ctx, rows: list[dict]) -> Preview:
    sh = Shown(ctx.currency)
    sh.title("Close a held provider result")
    for row in rows:
        sh.line("Held", held_text(row))
    sh.line("Closed", "It leaves the payments card and the daily line, and a later check takes it never again.")
    sh.book("Nothing is posted.")
    sh.footer("Close it only after you recorded it by hand. Nothing posts.")
    return Preview(sh.card(), _held_token(rows))


def _commit_held(ctx: Ctx, rows: list[dict]) -> Result:
    for row in rows:
        kept.close(ctx, row)
        audit(ctx, NAME, "pay_provider_state", row["row_id"], detail={"held": row["object"]})
    first = rows[0]
    text = (f"Closed the held {r._display(first['provider'])} result {first['object']}: it leaves the payments "
            "card and never posts.")
    return Result(text, {"held": first["object"], "provider": first["provider"], "state": "closed"})


def preview_close(ctx: Ctx, inp: CloseProviderResult) -> Preview:
    held = _the_held(ctx, inp)
    if held is not None:
        return _preview_held(ctx, held)
    row = _the_refund(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Close a provider refund")
    provider = r._display(row["provider"])
    charge = f" of charge {row['charge_id']}" if row["charge_id"] else ""
    sh.line("Refund", f"{provider} refund {row['object_id']}{charge}: "
                      f"{sh.amount(r._scaled(row['amount'], row['currency']))} {row['currency']}, "
                      f"made {row['occurred_on']:%d %b %Y}")
    sh.line("Why", "These books hold no result of the card payment it refunds, and it names no invoice.")
    sh.line("Closed", "It leaves the staged results and the daily line, and a later check stages it never again.")
    sh.book("Nothing is posted.")
    sh.footer("Close it only if these books never held that payment. Nothing posts.")
    return Preview(sh.card(), _token(row))


def read_set_close(ctx: Ctx, inp: CloseProviderResult) -> list[tuple[str, str]]:
    held = _the_held(ctx, inp)
    if held is not None:
        return [("company", ctx.company_id), *(("pay_provider_state", row["row_id"]) for row in held)]
    return [("company", ctx.company_id), ("pay_finding", _the_refund(ctx, inp)["id"])]


def commit_close(ctx: Ctx, inp: CloseProviderResult, key: str) -> Result:
    held = _the_held(ctx, inp)
    if held is not None:
        return _commit_held(ctx, held)
    row = _the_refund(ctx, inp)
    t.set_finding(ctx.conn, row["id"], row["kind"], row["amount"], row["fee"], row["arrival_on"], "closed",
                  row["posted_ref"], row["posted_at"], row["link_id"], row["invoice_number"])
    amount = _amount(row)
    audit(ctx, NAME, "pay_finding", row["id"],
          detail={"refund": row["object_id"], "amount": amount, "currency": row["currency"]})
    sh = Shown(ctx.currency)
    shown = f"{sh.amount(r._scaled(row['amount'], row['currency']), 'refund', row['object_id'])} {row['currency']}"
    text = (f"Closed {r._display(row['provider'])} refund {row['object_id']} of {shown}: it leaves the staged "
            "results and never posts.")
    data = {"refund": row["object_id"], "amount": amount, "currency": row["currency"], "state": "closed"}
    return Result(text, data, [shown], sh.amounts)


CONTRACT = WriteContract(
    NAME, r.CALLER, "write",
    ("Close a staged card refund of a payment these books never held, such as a card payment taken outside "
     "ERPClaw: it leaves the staged results. Also close a result the payments check held, once the owner recorded "
     "it by hand. Posts nothing."),
    CloseProviderResult, preview=preview_close, commit=commit_close, read_set=read_set_close,
    find_by_operation_key=r.results_by_key, moves_money=False, amounts=("refund",),
    no_date_reason={"en": "Closing a staged refund or a held result posts nothing."})

CONTRACTS = [CONTRACT]
DECLARES: dict = {"tool_areas": {NAME: ToolPlace(area="payments", place=500)}}

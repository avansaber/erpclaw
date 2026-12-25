"""Undo a credit note, a discount, a write-off or a refund: the exact mirror of its posting.

The four documents' tables are insert-only, so a document's undo is its reversal posting itself: from the
reversal's date the document no longer counts in the invoice's open amount, the cancel guard, the reports, the
statement or the exports (each reads the reversal posting). A credit note, a discount or a write-off gives its
amount back to the invoice's outstanding; a refund gives back to each payment exactly the credit it took from
its money ahead, and each invoice it stood on is paid again by the part it gave back there.

Each card is in the shape of `cancel_invoice`: the mirror, dated today unless the owner said a date, never before
the original; a second undo is refused by the ledger. The reversal posting is written first, then the invoice or
payment row, so the database rules (sales_0020) find the reversal by its posting.

A document paired with a bank line leaves that line in the same commit when the month is open: the line is open
again with its rest. A closed statement stays closed, and the undo waits on the list of the next card.
"""
from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.money import fmt, fmt_qty, to_decimal
from erpclaw_core.plugins import call_service, manifest_of

from . import service as s
from . import tables as t

KINDS = {"credit_note": ("sales_credit_note", "credit note"), "discount": ("sales_discount", "discount"),
         "write_off": ("sales_write_off", "write-off"), "refund": ("sales_refund", "refund")}
BANK_WORDS = ("If a bank line is paired with it: in an open month that line is open again. A closed statement "
              "stays closed, and this undo waits on the list.")


def _money(sh: Shown, v: Decimal, what: str | None = None, of: str | None = None) -> str:
    return f"{sh.amount(v, what, of)} {sh.currency}"


@dataclass
class UndoPlan:
    """What one undo writes, worked out from the books: the card shows it, the read set names its rows, and the
    commit writes exactly it (planned again under the commit's locks)."""
    kind: str                     # credit_note, discount, write_off or refund
    document: dict                # the document's row
    label: str                    # how the owner names it: its number, or the invoice's kind and date
    amount: Decimal
    when: date
    original: dict                # its posting
    mirror: list                  # the posting's lines mirrored
    invoice: dict | None = None   # the invoice it lowered (not a refund)
    outstanding: Decimal | None = None
    status: str | None = None
    payments: list[tuple[dict, Decimal]] = field(default_factory=list)  # a refund's payments and the credit back
    # a refund's invoices: (invoice as read, money it gave back there, outstanding after, status after)
    invoices: list[tuple[dict, Decimal, Decimal, str]] = field(default_factory=list)
    stock: dict | None = None     # a credit note's returns, reversed
    deposits: list = field(default_factory=list)  # the deposits a whole credit note put back, taken off again


def _reversal(ctx: Ctx, voucher_type: str, voucher_id: str) -> dict | None:
    original = ctx.conn.execute(select(m.posting.c.id).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == voucher_type,
        m.posting.c.voucher_id == voucher_id)).scalar()
    return None if original is None else ctx.conn.execute(select(m.posting).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.reverses_posting_id == original)).mappings().first()


def _standing(ctx: Ctx, voucher_type: str, voucher_id: str) -> bool:
    return _reversal(ctx, voucher_type, voucher_id) is None


def _check_moves(ctx: Ctx, label: str, posting_id: str) -> None:
    """Refuse while a recategorize journal that still stands has moved a line of the posting: its mirror would leave
    the moved amount on the new account and take it below zero on the old one. An undone move put the line back."""
    try:
        moved = call_service(ctx, "sales", "transactions.move_journals", {"posting_id": posting_id})["journals"]
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return
    standing = [n for n in moved if _standing(ctx, "journal", n)]
    if standing:
        raise Refusal(f"A line of {label} was moved to another account by journal {', '.join(standing)}. Reverse "
                      f"{standing[0]} first, then undo {label}.", "moved_by_journal", options=standing)


def _mirror(ctx: Ctx, voucher_type: str, voucher_id: str, label: str, when: date) -> tuple[dict, list]:
    if when > ctx.today:
        raise Refusal("A reversal can't be dated in the future.", "future_date")
    original = ledger.posting_for_voucher(ctx, voucher_type, voucher_id)
    if not _standing(ctx, voucher_type, voucher_id):
        raise Refusal(f"{label} is already reversed.", "already_reversed")
    _check_moves(ctx, label, original["id"])
    return original, ledger.check_reverse(ctx, original["id"], when)


def _invoice(ctx: Ctx, invoice_id: str) -> dict:
    return dict(ctx.conn.execute(select(t.invoice).where(
        t.invoice.c.company_id == ctx.company_id, t.invoice.c.id == invoice_id)).mappings().one())


def _standing_rows(ctx: Ctx, table, voucher_type: str, invoice_id: str) -> list[dict]:
    rows = ctx.conn.execute(select(table).where(table.c.company_id == ctx.company_id,
                                                table.c.invoice_id == invoice_id)).mappings()
    return [dict(r) for r in rows if _standing(ctx, voucher_type, r["id"])]


def _invoice_after(ctx: Ctx, kind: str, inv: dict, doc: dict, amount: Decimal) -> tuple[Decimal, str]:
    """The invoice's outstanding and status once the document is undone, from its amounts by the one rule
    (`s.new_status`). A written-off invoice takes no undo but the undo of its write-off."""
    if inv["status"] == "written_off" and kind != "write_off":
        raise Refusal(s.written_off_words(inv), "is_written_off", next_action="reverse_write_off")
    after = to_decimal(inv["outstanding"]) + amount
    if kind == "credit_note":
        return after, s.invoice_status(ctx, inv, after, "undo", credits=-amount)
    return after, s.invoice_status(ctx, inv, after, "undo", cuts=-amount)


# ---------- the plans ----------

def _issued(said: str) -> str:
    return said.strip().upper()


def plan_credit_note(ctx: Ctx, said: str, when: date) -> UndoPlan:
    from . import stock_sales as ss

    wanted = _issued(said)
    row = ctx.conn.execute(select(t.credit_note).where(t.credit_note.c.company_id == ctx.company_id,
                                                       t.credit_note.c.number == wanted)).mappings().first()
    if row is None:
        raise Refusal(f"I can't find credit note '{said}'.", "credit_note_unknown", field="credit_note")
    doc = dict(row)
    original, mirror = _mirror(ctx, "sales_credit_note", doc["id"], doc["number"], when)
    inv = _invoice(ctx, doc["invoice_id"])
    amount = to_decimal(doc["total"])
    after, status = _invoice_after(ctx, "credit_note", inv, doc, amount)
    deposits = _refuse_deposit_undo(ctx, doc, inv)
    returned = ctx.conn.execute(select(t.credit_note_return.c.id).join(
        t.credit_note_line, (t.credit_note_line.c.company_id == t.credit_note_return.c.company_id)
        & (t.credit_note_line.c.id == t.credit_note_return.c.credit_note_line_id)).where(
        t.credit_note_return.c.company_id == ctx.company_id,
        t.credit_note_line.c.credit_note_id == doc["id"])).scalars().all()
    stock = None
    if returned:
        out = ss.stock(ctx, "preview_reverse", original={"voucher_type": "sales_credit_note", "voucher": doc["id"]},
                       reversal_date=when.isoformat())
        stock = {**out, "read_set": [(t.credit_note_return.name, r) for r in returned]
                 + [tuple(r) for r in out["read_set"]]}
    return UndoPlan("credit_note", doc, doc["number"], amount, when, original, mirror, inv, after, status,
                    stock=stock, deposits=deposits)


def _refuse_deposit_undo(ctx: Ctx, doc: dict, inv: dict) -> list[dict]:
    """The deposits a whole credit note of a final invoice put back, which its undo takes off the final again:
    only while each is still free (not given back, not cancelled). Another credit note of a final is not undone
    while its whole credit note stands: that one took everything that was left."""
    line, note = t.credit_note_line, t.credit_note
    ids = ctx.conn.execute(select(line.c.deposit_invoice_id).where(
        line.c.company_id == ctx.company_id, line.c.credit_note_id == doc["id"],
        line.c.deposit_invoice_id.is_not(None)).order_by(line.c.line_no)).scalars().all()
    if not ids:
        whole = ctx.conn.execute(select(note.c.number).where(
            note.c.company_id == ctx.company_id, note.c.invoice_id == inv["id"], note.c.id != doc["id"],
            s.note_standing(ctx, note.c.id),
            select(line.c.id).where(line.c.company_id == ctx.company_id, line.c.credit_note_id == note.c.id,
                                    line.c.deposit_invoice_id.is_not(None)).exists())).scalar()
        if whole is not None:
            raise Refusal(f"{whole} credits everything that was left on {inv['number']}, with its deposit. "
                          f"Undo {whole} first.", "whole_credit_stands", next_action="reverse_credit_note",
                          options=[whole])
        return []
    out = []
    for deposit_id in ids:
        dep = _invoice(ctx, deposit_id)
        if dep["status"] == "cancelled":
            raise Refusal(f"Deposit {dep['number']} is cancelled, so {doc['number']} can't be undone: "
                          f"{inv['number']} would take it off again. Make a new invoice for what is sold instead.",
                          "deposit_cancelled")
        back = ctx.conn.execute(select(note.c.number).where(
            note.c.company_id == ctx.company_id, note.c.invoice_id == deposit_id,
            s.note_standing(ctx, note.c.id)).order_by(note.c.number)).scalar()
        if back is not None:
            raise Refusal(f"Deposit {dep['number']} was given back by {back}, so {doc['number']} can't take it off "
                          f"{inv['number']} again. Undo {back} first.", "deposit_given_back",
                          next_action="reverse_credit_note", options=[back])
        out.append(dep)
    return out


def _pick(ctx: Ctx, kind: str, table, voucher_type: str, said_invoice: str, which: int | None) -> tuple[dict, dict]:
    inv = s.find_invoice(ctx, said_invoice)
    rows = sorted(_standing_rows(ctx, table, voucher_type, inv["id"]),
                  key=lambda r: (r["posting_date"], ledger.posting_for_voucher(ctx, voucher_type, r["id"])["seq"]))
    word = KINDS[kind][1]
    if not rows:
        raise Refusal(f"{inv['number']} has no {word} to undo.", f"no_{kind}", field="invoice")
    if which is not None:
        if which > len(rows):
            raise Refusal(f"{inv['number']} has {len(rows)} {word}{'s' if len(rows) != 1 else ''} standing.",
                          f"no_{kind}", field="which")
        return inv, rows[which - 1]
    if len(rows) > 1:
        labels = [f"{fmt(r['amount'], ctx.currency)} {ctx.currency} of {r['posting_date']:%d %b %Y}" for r in rows]
        raise Refusal(f"{inv['number']} has {len(rows)} {word}s: {'; '.join(labels)}. Which one?",
                      f"{kind}_ambiguous", options=labels, field="which",
                      choices=[{"label": lb, "ref": {"invoice": inv["number"], "which": k}}
                               for k, lb in enumerate(labels, 1)])
    return inv, rows[0]


def plan_discount(ctx: Ctx, said_invoice: str, which: int | None, when: date, kind: str = "discount") -> UndoPlan:
    table, vtype = (t.discount, "sales_discount") if kind == "discount" else (t.writeoff, "sales_write_off")
    inv, doc = _pick(ctx, kind, table, vtype, said_invoice, which)
    label = f"the {KINDS[kind][1]} of {fmt(doc['amount'], ctx.currency)} {ctx.currency} on {inv['number']}"
    original, mirror = _mirror(ctx, vtype, doc["id"], label, when)
    amount = to_decimal(doc["amount"])
    after, status = _invoice_after(ctx, kind, inv, doc, amount)
    return UndoPlan(kind, doc, label, amount, when, original, mirror, inv, after, status)


def plan_refund(ctx: Ctx, said: str, when: date) -> UndoPlan:
    wanted = _issued(said)
    row = ctx.conn.execute(select(t.refund).where(t.refund.c.company_id == ctx.company_id,
                                                  t.refund.c.number == wanted)).mappings().first()
    if row is None:
        raise Refusal(f"I can't find refund '{said}'.", "refund_unknown", field="refund")
    doc = dict(row)
    original, mirror = _mirror(ctx, "sales_refund", doc["id"], doc["number"], when)
    rows = ctx.conn.execute(select(t.refund_allocation.c.amount, t.refund_allocation.c.invoice_id, t.payment).join(
        t.payment, (t.payment.c.company_id == t.refund_allocation.c.company_id)
        & (t.payment.c.id == t.refund_allocation.c.payment_id)).where(
        t.refund_allocation.c.company_id == ctx.company_id, t.refund_allocation.c.refund_id == doc["id"])
        .order_by(t.payment.c.posting_date, t.payment.c.number)).mappings().all()
    parts = [({k: v for k, v in r.items() if k not in ("amount", "invoice_id")}, r["invoice_id"],
              to_decimal(r["amount"])) for r in rows]
    # A part from the money ahead goes back to its payment's credit; when the payment was undone since, nothing
    # holds it, and nothing must: the ledger and the list agree without a write on the payment.
    payments = [(p, amt) for p, invoice_id, amt in parts if invoice_id is None and p["status"] == "submitted"]
    invoices = []
    for invoice_id in dict.fromkeys(i for _, i, _ in parts if i is not None):
        inv = _invoice(ctx, invoice_id)
        back = sum((amt for _, i, amt in parts if i == invoice_id), Decimal(0))
        if inv["status"] == "written_off":
            raise Refusal(s.written_off_words(inv), "is_written_off", next_action="reverse_write_off")
        owed = to_decimal(inv["outstanding"])
        if owed < back:  # the undo would leave the invoice owing below zero
            customer = s.customer_name(ctx, inv["customer_id"])
            notes = [r["number"] for r in _standing_rows(ctx, t.credit_note, "sales_credit_note", inv["id"])]
            words = (f"{inv['number']} owes {fmt(owed, ctx.currency)} {ctx.currency}, less than the "
                     f"{fmt(back, ctx.currency)} that {doc['number']} gave back on it. If the "
                     f"{fmt(back, ctx.currency)} came back, record it as a payment from {customer}.")
            if notes:
                words += f" If both were a mistake, undo the credit note first ({', '.join(notes)})."
            raise Refusal(words, "refund_has_credit_note", next_action="record_payment")
        after = owed - back
        invoices.append((inv, back, after, s.invoice_status(ctx, inv, after, "undo", kept=back)))
    return UndoPlan("refund", doc, doc["number"], to_decimal(doc["amount"]), when, original, mirror,
                    payments=payments, invoices=invoices)


# ---------- the commit ----------

def _unlink_bank_line(ctx: Ctx, voucher_type: str, plan: UndoPlan) -> None:
    """The undone document leaves every bank line link, in the approved commit. A host without the bank plugin
    skips this (no bank links); books with the bank plugin off have none to remove. A discount or a write-off has
    no number of its own: the audit rows name its invoice."""
    from erpclaw_core.approvals import committing

    if manifest_of("bank") is None or committing(ctx) is None:
        return
    number = plan.document.get("number") or plan.invoice["number"]
    try:
        call_service(ctx, "sales", "bank.unlink_voucher",
                     {"voucher_type": voucher_type, "voucher_id": plan.document["id"], "number": number})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise


def apply_undo(ctx: Ctx, plan: UndoPlan) -> dict:
    """The stock returns back first (a credit note's), then the reversal posting, then the invoice or each payment
    (conditional on the figure read), then the bank line links. The caller holds the chain head."""
    from . import stock_sales as ss

    voucher_type = KINDS[plan.kind][0]
    doc = plan.document
    ledger.lock_chain(ctx)
    if plan.stock and plan.stock["mirror_entries"]:
        ss.stock(ctx, "reverse_movements", original={"voucher_type": voucher_type, "voucher": doc["id"]},
                 reversal_date=plan.when.isoformat(),
                 reversal={"voucher_type": f"{voucher_type}_reversal", "voucher": doc["id"]})
    ledger.reverse(ctx, plan.original["id"], plan.when)
    if plan.invoice is not None:
        inv = plan.invoice
        res = ctx.conn.execute(t.invoice.update().where(
            t.invoice.c.id == inv["id"], t.invoice.c.outstanding == inv["outstanding"],
            t.invoice.c.functional_outstanding == inv["functional_outstanding"]).values(
            outstanding=plan.outstanding,
            functional_outstanding=to_decimal(inv["functional_outstanding"]) + plan.amount,
            status=plan.status))
        if res.rowcount != 1:
            raise Refusal("That invoice changed while the undo was being saved; nothing was saved.", "conflict")
    for inv, back, after, status in plan.invoices:  # a refund's part on an invoice: it is paid again
        res = ctx.conn.execute(t.invoice.update().where(
            t.invoice.c.id == inv["id"], t.invoice.c.outstanding == inv["outstanding"],
            t.invoice.c.functional_outstanding == inv["functional_outstanding"]).values(
            outstanding=after, functional_outstanding=to_decimal(inv["functional_outstanding"]) - back,
            status=status))
        if res.rowcount != 1:
            raise Refusal("That invoice changed while the undo was being saved; nothing was saved.", "conflict")
    for pay, back in plan.payments:
        res = ctx.conn.execute(t.payment.update().where(
            t.payment.c.id == pay["id"], t.payment.c.unallocated == pay["unallocated"],
            t.payment.c.status == "submitted").values(unallocated=to_decimal(pay["unallocated"]) + back))
        if res.rowcount != 1:
            raise Refusal("That payment changed while the refund was being undone; nothing was saved.", "conflict")
    _unlink_bank_line(ctx, voucher_type, plan)
    if plan.kind == "refund":
        s.undo_provider_rows(ctx, voucher_type, doc["number"])
    audit(ctx, f"reverse_{plan.kind}", voucher_type, doc["id"],
          detail={"document": plan.label, "amount": str(plan.amount)})
    return {"label": plan.label}


# ---------- the cards ----------

def _card(ctx: Ctx, plan: UndoPlan, said_date: date | None, title: str) -> Preview:
    from . import stock_sales as ss
    from .invoices import _books, _period_warning

    sh = Shown(ctx.currency)
    word = KINDS[plan.kind][1]
    if plan.kind in ("credit_note", "refund"):
        sh.line(word.capitalize(), plan.document["number"])
    sh.line("Customer", s.customer_name(ctx, plan.document.get("customer_id") or plan.invoice["customer_id"]))
    sh.line("Amount", _money(sh, plan.amount))
    sh.line("Dated", f"{plan.document['posting_date']:%d %b %Y}")
    sh.line("Reversal date", f"{plan.when:%d %b %Y}")
    if said_date is None:
        iso = plan.when.isoformat()
        sh.filled("date", iso, "today", f"{iso}: you did not send date, so today is used.")
    if plan.invoice is not None:
        sh.line("Invoice", plan.invoice["number"])
        sh.line("Outstanding after", _money(sh, plan.outstanding))
        sh.line("Status after", plan.status)
    for pay, back in plan.payments:
        sh.line(pay["number"], f"credit back {_money(sh, back)}")
    for inv, back, after, status in plan.invoices:
        sh.line(inv["number"], f"{_money(sh, back)} paid again; it owes {_money(sh, after)}, "
                               f"{status.replace('_', ' ')}")
    if manifest_of("bank") is not None:
        sh.line("Bank line", BANK_WORDS)
    _books(sh, ctx, plan.mirror)
    for mv in (plan.stock or {}).get("mirror_entries", []):
        item = ss.items_by_id(ctx, [mv["item"]])[mv["item"]]
        warehouse = next(w for w in ss.holdings(ctx, item) if w["warehouse"] == mv["warehouse"])
        action = "restore" if mv["direction"] == "in" else "remove"
        sh.line(item["name"], f"{warehouse['name']}: {action} {fmt_qty(to_decimal(mv['qty']))} {item['unit']}, "
                f"value {sh.amount(to_decimal(mv['value']))} {ctx.currency}; afterward "
                f"{fmt_qty(to_decimal(mv['qty_after']))} {item['unit']}, "
                f"value {sh.amount(to_decimal(mv['value_after']))} {ctx.currency}")
    sh.book(f"The original entries stay; reversing entries are added on {plan.when:%d %b %Y}.")
    for w in _period_warning(ctx, plan.label, plan.original, plan.when):
        sh.warning(w)
    sh.title(title)
    figures = [(p["id"], p["unallocated"]) for p, _ in plan.payments] + [
        (i["id"], i["outstanding"], i["status"]) for i, _, _, _ in plan.invoices]
    inv = plan.invoice or {}
    # the approval amount: the reversed document's total in the books currency
    books = sum((ln.functional_debit if ln.functional_debit is not None else ln.debit
                 for ln in plan.mirror), Decimal(0))
    return Preview(sh.card(), state_token(plan.kind, plan.document["id"], plan.when, inv.get("outstanding"),
                                     inv.get("status"), json.dumps(figures, default=str)),
                   needs=ApprovalNeeds(amount=books))


def _read_set(ctx: Ctx, plan: UndoPlan) -> list[tuple[str, str]]:
    rows = [("company", ctx.company_id), ("fiscal_period", ledger.find_period(ctx, plan.when)["id"]),
            ("posting", plan.original["id"])]
    if plan.invoice is not None:
        rows.append(("sales_invoice", plan.invoice["id"]))
    rows += [("sales_invoice", d["id"]) for d in plan.deposits]
    rows += [("sales_payment", p["id"]) for p, _ in plan.payments]
    rows += [("sales_invoice", i["id"]) for i, _, _, _ in plan.invoices]
    if plan.stock is not None:
        rows += [*plan.stock["read_set"],
                 *[("item", mv["item"]) for mv in plan.stock["mirror_entries"]],
                 *[("stock_warehouse", mv["warehouse"]) for mv in plan.stock["mirror_entries"]]]
    return rows


def _result(ctx: Ctx, plan_kind: str, label: str, amount: Decimal, when: date, after: str) -> Result:
    sh = Shown(ctx.currency)
    shown = _money(sh, amount, "amount", label)
    return Result(f"Undid {label} ({shown}), reversed on {when:%d %b %Y}; the original entries are kept.{after}",
                  {"document": label, "amount": str(amount)}, [shown], sh.amounts)


def _after_text(ctx: Ctx, plan: UndoPlan) -> str:
    text = ""
    for before in ([plan.invoice] if plan.invoice is not None else []) + [i for i, _, _, _ in plan.invoices]:
        inv = _invoice(ctx, before["id"])
        text += f" {inv['number']} now owes {fmt(inv['outstanding'], ctx.currency)} {ctx.currency}."
    return text


def _commit(ctx: Ctx, plan: UndoPlan, key: str) -> Result:
    apply_undo(ctx, plan)
    result = _result(ctx, plan.kind, plan.label, plan.amount, plan.when, _after_text(ctx, plan))
    return result


def _by_key(ctx: Ctx, key: str) -> Result | None:
    """A committed undo by its operation key, from its outcome row (the documents' tables carry no undo key)."""
    o = ctx.conn.execute(select(m.operation_outcome).where(m.operation_outcome.c.key == key,
                                                           m.operation_outcome.c.company_id == ctx.company_id,
                                                           m.operation_outcome.c.status == "committed")).mappings().first()
    if o is None:
        return None
    r = json.loads(o["result_json"])
    return Result(r.get("text") or "", r.get("data") or {})


DATE = Field(default=None, description="The reversal date, only if the owner said one (ISO).")
WHICH = Field(default=None, ge=1, le=1000,
              description="Which of the invoice's standing ones, oldest first (1 is the oldest), only when asked.")


class ReverseCreditNote(Input):
    credit_note: str = Field(description="The credit note number the owner named, e.g. CN-2026-00001.", max_length=30)
    date: dt.date | None = DATE


class ReverseDiscount(Input):
    invoice: str = Field(description="The invoice number the discount was given on.", max_length=30)
    which: int | None = WHICH
    date: dt.date | None = DATE


class ReverseWriteOff(Input):
    invoice: str = Field(description="The invoice number the write-off was made on.", max_length=30)
    which: int | None = WHICH
    date: dt.date | None = DATE


class ReverseRefund(Input):
    refund: str = Field(description="The refund number the owner named, e.g. REF-2026-00001.", max_length=30)
    date: dt.date | None = DATE


def _plans():
    return {
        "reverse_credit_note": lambda ctx, inp: plan_credit_note(ctx, inp.credit_note, inp.date or ctx.today),
        "reverse_discount": lambda ctx, inp: plan_discount(ctx, inp.invoice, inp.which, inp.date or ctx.today),
        "reverse_write_off": lambda ctx, inp: plan_discount(ctx, inp.invoice, inp.which, inp.date or ctx.today,
                                                            "write_off"),
        "reverse_refund": lambda ctx, inp: plan_refund(ctx, inp.refund, inp.date or ctx.today),
    }


def _contract(name: str, model, words: str, title: str) -> WriteContract:
    plan = _plans()[name]
    return WriteContract(
        name, "sales", "write", words, model,
        preview=lambda ctx, inp: _card(ctx, plan(ctx, inp), inp.date, title),
        commit=lambda ctx, inp, key: _commit(ctx, plan(ctx, inp), key),
        find_by_operation_key=_by_key, read_set=lambda ctx, inp: _read_set(ctx, plan(ctx, inp)),
        amounts=("amount",), moves_money=True, policy_class="ask")


CONTRACTS = [
    _contract("reverse_credit_note", ReverseCreditNote,
              "Undo a credit note: the exact mirror of its posting; its returned goods go back out.",
              "Undo a credit note"),
    _contract("reverse_discount", ReverseDiscount,
              "Undo a discount given on an invoice after it was sent: the exact mirror of its posting.",
              "Undo a discount"),
    _contract("reverse_write_off", ReverseWriteOff,
              "Undo a write-off of an invoice: the exact mirror of its posting; the invoice is owed again.",
              "Undo a write-off"),
    _contract("reverse_refund", ReverseRefund,
              "Undo a refund to a customer: the exact mirror of its posting; the credit goes back to its payments, "
              "and an invoice it stood on is paid again.",
              "Undo a refund"),
]

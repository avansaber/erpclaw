"""Email a sales invoice to the customer on file.

Ported from Odoo's invoice mail (`account_move` picks the template by move
type: the invoice default, with a credit-note variant). Deliberate
deviation: the subject and body do not follow Odoo's mail template; they
follow the engine's own builder `service.invoice_email`, the same text the
creation card shows, scored line by line.

Only invoices send in 3.0: a credit note, reminder or statement number is
not an invoice number, so it is refused with `invoice_unknown`. The owner
approves the exact message on a card; on approve the message is queued in
the outbox and the runner delivers it. Sending stays asynchronous through
the `send_message` slot, as today. The folder connector counts as set up:
with only it on, the message queues without a sender and the runner writes
the file. Nothing is posted.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
from dataclasses import dataclass

from pydantic import Field
from sqlalchemy import Column, ForeignKey, ForeignKeyConstraint, String, Table, UniqueConstraint, select

from erpclaw_core import models as m
from erpclaw_core import outbox
from erpclaw_core import attachments as core_attachments
from erpclaw_core import files as core_files
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract
from erpclaw_core.db import Runtime, metadata
from erpclaw_core.money import fmt, fmt_qty, fmt_rate, to_decimal
from erpclaw_core.plugins import call_service

from . import attachments as at
from . import pay_links as pl
from . import service as s
from .addresses import customer_address


# The billing-address table moved to `addresses.py` (a move only);
# it is re-exported here so `send.customer_address` still resolves.


def _token(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def _email_state(ctx: Ctx) -> tuple[bool, outbox.SenderSnapshot | None, bool]:
    """The mail setup this card depends on: the SMTP path (the `send_message`
    slot filled, the sender settings) and the folder path (the
    `deliver_message` slot filled). A missing sender switches off email, not
    the invoice."""
    smtp_ok = outbox.slot_available(ctx.conn, "send_message")
    try:
        sender = outbox.sender(ctx)
    except Refusal as refusal:
        if refusal.code != "no_email_sender":
            raise
        sender = None
    folder_ok = outbox.slot_available(ctx.conn, "deliver_message")
    return smtp_ok, sender, folder_ok


@dataclass
class EmailPlan:
    """Everything the card shows and the commit queues, worked out from the
    books: the card shows it, the read set names its rows, and the commit
    queues exactly it (recomputed under the commit's locks)."""
    invoice: dict
    customer: dict
    priced: list[s.PricedLine]
    smtp_ok: bool
    sender: outbox.SenderSnapshot | None
    folder_ok: bool
    files: list | None = None
    files_total: int = 0
    pdf: dict | None = None


def _render_pdf(ctx: Ctx, number: str) -> dict:
    """The document's PDF through the sales_documents service: its bytes as
    base64 text (only plain data crosses a service), with the name, size and
    sha256 the card shows. Rendered in memory; stored only by the commit."""
    return call_service(ctx, "sales", "sales_documents.render_pdf", {"number": number})


def _billing_row_id(ctx: Ctx, customer_id: str) -> str | None:
    """The customer's billing address row id, None when none is set."""
    return ctx.conn.execute(select(customer_address.c.id).where(
        customer_address.c.company_id == ctx.company_id,
        customer_address.c.customer_id == customer_id, customer_address.c.kind == "billing")).scalar()


def _pdf_row(sh: Shown, pdf: dict) -> None:
    """The card's PDF row: its name, size and the first 12 of its sha256."""
    sh.line("PDF", f"{pdf['name']} ({at.fmt_size(pdf['size'])}, PDF, sha {pdf['sha256'][:12]}...)")


def _store_pdf(ctx: Ctx, pdf: dict, voucher_type: str, voucher_id: str) -> outbox.Attachment:
    """Store the rendered PDF with its render inputs and bind it as the
    mail's part: the same bytes for the same document reuse the row, and the
    outbox refuses any sha256 but the approved one."""
    data = base64.b64decode(pdf["pdf"])
    fid = core_files.put(ctx, data, "application/pdf", (voucher_type, voucher_id), render_inputs={
        "template": pdf["template"], "fpdf2": pdf["fpdf2"], "font": pdf["font"],
        "document": pdf["document"]})
    return outbox.Attachment(file_id=fid, name=pdf["name"], sha256=pdf["sha256"])


def _plan(ctx: Ctx, said: str, attach: bool, attach_pdf: bool = True) -> EmailPlan:
    """The invoice's message: the invoice must exist and be submitted (never a
    draft, never cancelled), the customer must have an email address, and
    mail must be set up (the SMTP path, or the folder connector). With
    `attach`, the invoice's files go along, at most 10 MB together with
    the PDF, refused on the card. With `attach_pdf`, its PDF goes along too,
    rendered in memory (stored only by the commit)."""
    inv = s.find_invoice(ctx, said)
    if inv["status"] == "draft":
        raise Refusal(f"{inv['number']} is a draft. Submit it, then email it.", "invoice_is_draft",
                      next_action="submit_invoice")
    if inv["status"] == "cancelled":
        raise Refusal(f"{inv['number']} is cancelled, so it can't be emailed.", "invoice_cancelled")
    cust = dict(ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == inv["customer_id"])).mappings().one())
    if not cust["email"]:
        raise Refusal(f"{cust['name']} has no email address on file.", "email_missing",
                      next_action="change_customer")
    smtp_ok, sender, folder_ok = _email_state(ctx)
    if not ((smtp_ok and sender is not None) or folder_ok):
        raise Refusal("Email isn't set up.", "email_not_set_up", next_action="switch_on_plugin")
    lines = s.invoice_lines(ctx, inv["id"])
    ids = [ln["item_id"] for ln in lines if ln["item_id"] is not None]
    items = {r["id"]: dict(r) for r in ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id,
        m.item.c.id.in_(ids))).mappings()} if ids else {}
    aids = [ln.get("account_id") for ln in lines if ln.get("account_id") is not None]
    accounts = {r["id"]: dict(r) for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id,
        m.account.c.id.in_(aids))).mappings()} if aids else {}
    priced = []
    for ln in lines:
        if ln["item_id"] is None:
            priced.append(s.PricedLine(
                None, ln["quantity"], ln["rate"], ln["amount"],
                s.account_line_text(ln.get("note"), accounts.get(ln.get("account_id"), {}).get("name"), inv)))
        else:
            priced.append(s.PricedLine(items[ln["item_id"]], ln["quantity"], ln["rate"], ln["amount"]))
    files = core_attachments.files_for(ctx, "sales_invoice", inv["id"]) if attach else []
    pdf = _render_pdf(ctx, inv["number"]) if attach_pdf else None
    total = at.check_mail_size(files, f"Invoice {inv['number']}", pdf) if files else 0
    return EmailPlan(inv, cust, priced, smtp_ok, sender, folder_ok, files, total, pdf)


def _file_rows(sh: Shown, files: list, total: int) -> None:
    """The card's file rows: each file and the total. The caller adds none without files."""
    for f in files:
        sh.line("File", at.file_text(f["name"], f["size"], f["media_type"]))
    n = len(files)
    sh.line("Files", f"{n} file{'s' if n != 1 else ''}, {at.fmt_size(total)}"
                     f"{' together' if n > 1 else ''}")


def _left_out_row(sh: Shown, files: list, total: int, kind: str) -> None:
    """The card's row when the owner asked to send without the document's files."""
    n = len(files)
    sh.line("Files", f"Left out as you asked: {n} file{'s' if n != 1 else ''} "
                     f"({at.fmt_size(total)} together) stay{'s' if n == 1 else ''} with the {kind}.")


# ---------- email_invoice ----------

class EmailInvoice(Input):
    invoice: str = Field(description="The invoice number, e.g. INV-2026-00007.", max_length=30)
    attach_files: bool = Field(default=True,
                               description="Attach the invoice's files to the mail. "
                                           "false only if the owner asked to send without them.")
    attach_pdf: bool = Field(default=True,
                             description="Attach the invoice's PDF to the mail. "
                                         "false only if the owner asked to send without it.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Sending an invoice posts nothing to the books."""
        return True


def preview_email(ctx: Ctx, inp: EmailInvoice) -> Preview:
    plan = _plan(ctx, inp.invoice, inp.attach_files, inp.attach_pdf)
    inv, cust = plan.invoice, plan.customer
    sh = Shown(ctx.currency)
    sh.line("To", cust["email"])
    s.invoice_email(cust, inv["number"], plan.priced, inv["total"], inv["due_date"], ctx, shown=sh,
                    currency=inv["currency"])
    link = pl.invoice_link(ctx, inv["id"])
    if link is not None:
        sh.line("Pay link", f"{link['url']} ({pl.provider_title(link['provider'])}): "
                            "the mail and its PDF show it")
    if inp.attach_files:
        if plan.files:
            _file_rows(sh, plan.files, plan.files_total)
    else:
        left_out = core_attachments.files_for(ctx, "sales_invoice", inv["id"])
        if left_out:
            _left_out_row(sh, left_out, sum(f["size"] for f in left_out), "invoice")
    if plan.pdf is not None:
        _pdf_row(sh, plan.pdf)
    sh.book("Nothing is posted.")
    sh.title("Email an invoice")
    # Approval recomputes this preview under its locks and compares the card
    # digest before commit. Keep that snapshot for the final re-read.
    ctx.extra["sales_email_invoice"] = (plan.smtp_ok, plan.sender, plan.folder_ok)
    ctx.extra["sales_email_files"] = at.files_snapshot(plan.files or [])
    token = _token(inv["id"], inv["number"], inv["total"], inv["due_date"], cust["id"], cust["name"],
                   cust["email"], ctx.company_name, ctx.currency, plan.smtp_ok,
                   plan.sender and (plan.sender.from_address, plan.sender.from_name, plan.sender.reply_to),
                   plan.folder_ok, inp.attach_files, inp.attach_pdf,
                   *[(p.item["id"], p.item["name"], p.quantity, p.rate, p.amount) if p.item is not None
                     else (None, p.text, p.quantity, p.rate, p.amount) for p in plan.priced],
                   *[(f["file_id"], f["name"], f["size"], f["sha256"]) for f in (plan.files or [])],
                   *((plan.pdf["name"], plan.pdf["size"], plan.pdf["sha256"]) if plan.pdf is not None
                     else ("no-pdf",)),
                   *((link["provider"], link["url"]) if link is not None else ()))
    return Preview(sh.card(), token)


def read_set_email(ctx: Ctx, inp: EmailInvoice) -> list[tuple[str, str]]:
    plan = _plan(ctx, inp.invoice, inp.attach_files, inp.attach_pdf)
    stored = s.invoice_lines(ctx, plan.invoice["id"])
    rows = [("company", ctx.company_id), ("sales_invoice", plan.invoice["id"]),
            ("party", plan.customer["id"]),
            *[("sales_invoice_line", ln["id"]) for ln in stored],
            *[("item", p.item["id"]) for p in plan.priced if p.item is not None],
            *[("account", ln["account_id"]) for ln in stored if ln.get("account_id") is not None],
            ("plugin_install", "email"),  # absence is bound too
            ("plugin_install", "email_folder")]  # absence is bound too
    if plan.sender is not None and plan.sender.read_entry is not None:
        rows.append(plan.sender.read_entry)
    rows.extend(("attachment", f["id"]) for f in
                core_attachments.files_for(ctx, "sales_invoice", plan.invoice["id"]))
    billing = _billing_row_id(ctx, plan.customer["id"])
    if billing is not None:
        rows.append(("sales_customer_address", billing))
    return rows


def _email_result(number: str, to: str) -> Result:
    return Result(f"Queued invoice {number} to {to}.", {"number": number, "to": to})


def commit_email(ctx: Ctx, inp: EmailInvoice, key: str) -> Result:
    plan = _plan(ctx, inp.invoice, inp.attach_files, inp.attach_pdf)
    approved = ctx.extra["sales_email_invoice"]

    def check_email() -> None:
        if _email_state(ctx) != approved:
            # Core rolls back the entire approval and makes a fresh card for
            # this exception, including drift after its initial digest check.
            from erpclaw_core.approvals import _Changed
            raise _Changed()

    check_email()
    smtp_ok, sender, _ = approved
    use_sender = sender if smtp_ok and sender is not None else None
    subject, body = s.invoice_email(plan.customer, plan.invoice["number"], plan.priced, plan.invoice["total"],
                                    plan.invoice["due_date"], ctx, currency=plan.invoice["currency"])
    link = pl.invoice_link(ctx, plan.invoice["id"])
    if link is not None:
        body = f"{body}\nPay online: {link['url']}"
    # Run after the message is built and immediately before queueing. A
    # changed approval rolls the queueing back too.
    check_email()
    parts = at.snapshot_attachments(ctx.extra.get("sales_email_files") or ()) if inp.attach_files else ()
    if plan.pdf is not None:
        parts = (*parts, _store_pdf(ctx, plan.pdf, "sales_invoice", plan.invoice["id"]))
    outbox.enqueue(ctx, "send_message", plan.customer["email"], subject, body, key, sender=use_sender,
                   attachments=parts)
    return _email_result(plan.invoice["number"], plan.customer["email"])


def email_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(m.outbox).where(
        m.outbox.c.company_id == ctx.company_id, m.outbox.c.operation_key == key,
        m.outbox.c.slot == "send_message")).mappings().first()
    if row is None:
        return None
    row = dict(row)
    head, _, _ = row["subject"].partition(" from ")
    return _email_result(head.removeprefix("Invoice "), row["recipient"])


CONTRACT = WriteContract(
    "email_invoice", "sales", "write",
    "Email an invoice to the customer on file.",
    EmailInvoice, preview=preview_email, commit=commit_email,
    find_by_operation_key=email_by_key, read_set=read_set_email,
    amounts=(), moves_money=False,
    no_date_reason={"en": "Sending an invoice posts nothing to the books."})


# ---------- email_estimate ----------
def estimate_email(customer: dict, number: str, lines: list[dict], total, valid_till: dt.date,
                   ctx: Ctx, *, shown: Shown | None = None) -> tuple[str, str]:
    """One text builder for the card and the message, mirroring `service.invoice_email`: the card shows it, the
    commit queues exactly it. A quote carries no due date; it carries its last valid date."""
    subject = f"Quote {number} from {ctx.company_name}"
    if shown is not None:
        shown.line("Email subject", subject)
    body_lines = []

    def line(value: str) -> None:
        body_lines.append(value)
        if shown is not None:
            shown.line("Email body", value)

    for value in (f"Hello {customer['name']},", "", f"Please find quote {number} below.", ""):
        line(value)
    for ln in lines:
        quantity, rate, amount = (to_decimal(ln["quantity"]), to_decimal(ln["rate"]),
                                  to_decimal(ln["amount"]))
        show_rate = shown.unit_price(rate) if shown is not None else fmt_rate(rate, ctx.currency)
        show_amount = shown.amount(amount) if shown is not None else fmt(amount, ctx.currency)
        line(f"  {fmt_qty(quantity)} x {ln['item']} @ {show_rate} = {show_amount}")
    line("")
    show_total = shown.amount(to_decimal(total)) if shown is not None else fmt(to_decimal(total),
                                                                               ctx.currency)
    for value in (f"Total: {show_total} {ctx.currency}", f"Valid till: {valid_till:%d %b %Y}", "",
                  f"Thank you, {ctx.company_name}"):
        line(value)
    return subject, "\n".join(body_lines)


@dataclass
class EstimatePlan:
    """Everything the card shows and the commit queues, worked out from the
    books: the card shows it, the read set names its rows, and the commit
    queues exactly it (recomputed under the commit's locks)."""
    quote: dict
    customer: dict
    smtp_ok: bool
    sender: outbox.SenderSnapshot | None
    folder_ok: bool
    files: list | None = None
    files_total: int = 0
    pdf: dict | None = None


def _plan_estimate(ctx: Ctx, said: str, attach: bool, attach_pdf: bool = True) -> EstimatePlan:
    """The quote's message: the quote must exist, the customer must have an
    email address, and mail must be set up (the SMTP path, or the folder
    connector). With `attach`, the quote's files go along, at most 10 MB
    together with the PDF, refused on the card. With `attach_pdf`, its PDF
    goes along too, rendered in memory (stored only by the commit)."""
    quote = call_service(ctx, "sales", "sales_quotes.get_estimate", {"estimate_id": said})
    cust = dict(ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == quote["customer_id"])).mappings().one())
    if not cust["email"]:
        raise Refusal(f"{cust['name']} has no email address on file.", "email_missing",
                      next_action="change_customer")
    smtp_ok, sender, folder_ok = _email_state(ctx)
    if not ((smtp_ok and sender is not None) or folder_ok):
        raise Refusal("Email isn't set up.", "email_not_set_up", next_action="switch_on_plugin")
    files = core_attachments.files_for(ctx, "sales_estimate", quote["id"]) if attach else []
    pdf = _render_pdf(ctx, quote["number"]) if attach_pdf else None
    total = at.check_mail_size(files, f"Quote {quote['number']}", pdf) if files else 0
    return EstimatePlan(quote, cust, smtp_ok, sender, folder_ok, files, total, pdf)


class EmailEstimate(Input):
    estimate: str = Field(description="The quote number, e.g. EST-2026-00001.", max_length=30)
    attach_files: bool = Field(default=True,
                               description="Attach the quote's files to the mail. "
                                           "false only if the owner asked to send without them.")
    attach_pdf: bool = Field(default=True,
                             description="Attach the quote's PDF to the mail. "
                                         "false only if the owner asked to send without it.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Sending a quote posts nothing to the books."""
        return True


def preview_estimate(ctx: Ctx, inp: EmailEstimate) -> Preview:
    plan = _plan_estimate(ctx, inp.estimate, inp.attach_files, inp.attach_pdf)
    quote, cust = plan.quote, plan.customer
    valid_till = dt.date.fromisoformat(quote["valid_till"])
    sh = Shown(ctx.currency)
    sh.line("To", cust["email"])
    estimate_email(cust, quote["number"], quote["lines"], quote["total"], valid_till, ctx, shown=sh)
    if inp.attach_files:
        if plan.files:
            _file_rows(sh, plan.files, plan.files_total)
    else:
        left_out = core_attachments.files_for(ctx, "sales_estimate", quote["id"])
        if left_out:
            _left_out_row(sh, left_out, sum(f["size"] for f in left_out), "quote")
    if plan.pdf is not None:
        _pdf_row(sh, plan.pdf)
    sh.book("Nothing is posted.")
    sh.title("Email a quote")
    # Approval recomputes this preview under its locks and compares the card
    # digest before commit. Keep that snapshot for the final re-read.
    ctx.extra["sales_email_estimate"] = (plan.smtp_ok, plan.sender, plan.folder_ok)
    ctx.extra["sales_estimate_files"] = at.files_snapshot(plan.files or [])
    token = _token(quote["id"], quote["number"], quote["total"], quote["valid_till"], cust["id"],
                   cust["name"], cust["email"], ctx.company_name, ctx.currency, plan.smtp_ok,
                   plan.sender and (plan.sender.from_address, plan.sender.from_name,
                                    plan.sender.reply_to),
                   plan.folder_ok, inp.attach_files, inp.attach_pdf,
                   *[(ln["item_id"], ln["item"], ln["quantity"], ln["rate"], ln["amount"])
                     for ln in quote["lines"]],
                   *[(f["file_id"], f["name"], f["size"], f["sha256"]) for f in (plan.files or [])],
                   *((plan.pdf["name"], plan.pdf["size"], plan.pdf["sha256"]) if plan.pdf is not None
                     else ("no-pdf",)))
    return Preview(sh.card(), token)


def read_set_estimate(ctx: Ctx, inp: EmailEstimate) -> list[tuple[str, str]]:
    plan = _plan_estimate(ctx, inp.estimate, inp.attach_files, inp.attach_pdf)
    rows = [("company", ctx.company_id), ("sales_estimate", plan.quote["id"]),
            ("party", plan.customer["id"]),
            *[("sales_estimate_line", ln["id"]) for ln in plan.quote["lines"]],
            *[("item", ln["item_id"]) for ln in plan.quote["lines"]],
            ("plugin_install", "email"),  # absence is bound too
            ("plugin_install", "email_folder")]  # absence is bound too
    if plan.sender is not None and plan.sender.read_entry is not None:
        rows.append(plan.sender.read_entry)
    rows.extend(("attachment", f["id"]) for f in
                core_attachments.files_for(ctx, "sales_estimate", plan.quote["id"]))
    billing = _billing_row_id(ctx, plan.customer["id"])
    if billing is not None:
        rows.append(("sales_customer_address", billing))
    return rows


def _estimate_result(number: str, to: str) -> Result:
    return Result(f"Queued quote {number} to {to}.", {"number": number, "to": to})


def commit_estimate(ctx: Ctx, inp: EmailEstimate, key: str) -> Result:
    plan = _plan_estimate(ctx, inp.estimate, inp.attach_files, inp.attach_pdf)
    approved = ctx.extra["sales_email_estimate"]

    def check_email() -> None:
        if _email_state(ctx) != approved:
            # Core rolls back the entire approval and makes a fresh card for
            # this exception, including drift after its initial digest check.
            from erpclaw_core.approvals import _Changed
            raise _Changed()

    check_email()
    smtp_ok, sender, _ = approved
    use_sender = sender if smtp_ok and sender is not None else None
    valid_till = dt.date.fromisoformat(plan.quote["valid_till"])
    subject, body = estimate_email(plan.customer, plan.quote["number"], plan.quote["lines"],
                                   plan.quote["total"], valid_till, ctx)
    # Run after the message is built and immediately before queueing. A
    # changed approval rolls the queueing back too.
    check_email()
    parts = at.snapshot_attachments(ctx.extra.get("sales_estimate_files") or ()) if inp.attach_files else ()
    if plan.pdf is not None:
        parts = (*parts, _store_pdf(ctx, plan.pdf, "sales_estimate", plan.quote["id"]))
    outbox.enqueue(ctx, "send_message", plan.customer["email"], subject, body, key, sender=use_sender,
                   attachments=parts)
    return _estimate_result(plan.quote["number"], plan.customer["email"])


def estimate_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(m.outbox).where(
        m.outbox.c.company_id == ctx.company_id, m.outbox.c.operation_key == key,
        m.outbox.c.slot == "send_message")).mappings().first()
    if row is None:
        return None
    row = dict(row)
    head, _, _ = row["subject"].partition(" from ")
    return _estimate_result(head.removeprefix("Quote "), row["recipient"])


ESTIMATE_CONTRACT = WriteContract(
    "email_estimate", "sales", "write",
    "Email a quote to the customer on file.",
    EmailEstimate, preview=preview_estimate, commit=commit_estimate,
    find_by_operation_key=estimate_by_key, read_set=read_set_estimate,
    amounts=(), moves_money=False,
    no_date_reason={"en": "Sending a quote posts nothing to the books."})

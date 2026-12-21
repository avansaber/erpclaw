"""Email a purchase order to the supplier on file.

The shape follows the invoice mail, without importing it: the person
approves the exact message on a card; on approval the message queues in
the outbox with the order's PDF. The PDF is rendered once through the
hub in the plan and those exact bytes are stored at the commit, so the
mail binds the PDF's sha256. The first send stamps the order and moves
it to sent; a later mail queues another message and moves nothing. A mail
these books can never send stamps and moves nothing.
Nothing is posted.
"""
from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass

from pydantic import Field
from sqlalchemy import select, update

from erpclaw_core import models as m
from erpclaw_core import outbox
from erpclaw_core import files as core_files
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract
from erpclaw_core.contracts import state_token as _token
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.documents import DocumentModel, branding, pdf_name, render_pdf
from erpclaw_core.money import fmt, fmt_qty, fmt_rate

from . import order_document as od
from . import order_tables
from . import progress as pg


# Mail goes out through the SMTP app `email` or the folder app `email_folder`.
# The refusal names the action that sets mail up, by the same rule as the
# sales mail: the sender card when `email` is on without a sender (the owner's
# card only), else the mail app these books record and keep off (`email` first,
# as the owner installed it), else no action, as no mail app is installed.
_MAIL_APPS = ("email", "email_folder")


def _mail_not_set_up(ctx: Ctx, smtp_ok: bool, sender) -> Refusal:
    if smtp_ok and sender is None:
        return Refusal("Email isn't set up: the email sender is not saved. "
                       "Only the owner can set up the email sender.", "email_not_set_up",
                       next_action="update_email_sender")
    off = {name for name, status in ctx.conn.execute(
        select(m.plugin_install.c.name, m.plugin_install.c.status).where(
            m.plugin_install.c.name.in_(_MAIL_APPS))) if status == "disabled"}
    for name in _MAIL_APPS:
        if name in off:
            return Refusal("Email isn't set up.", "email_not_set_up", next_action="switch_on_plugin",
                           next_fields={"plugin": name})
    return Refusal("Email isn't set up: no mail app is installed in these books.", "email_not_set_up")


def _fmt_size(size: int) -> str:
    """A file size as the approver reads it: exact bytes below 1 KB, else KB or MB."""
    if size < 1024:
        return f"{size} bytes"
    if size < 1024 * 1024:
        return f"{size / 1024:g} KB"
    return f"{size / (1024 * 1024):g} MB"


def order_email(supplier: dict, order: dict, priced: list[dict], ctx: Ctx, *,
                shown: Shown | None = None) -> tuple[str, str]:
    """One text builder for the card and the message: the card shows it, the
    commit queues exactly it. Each line shows its quantity, rate and amount,
    then the total and the delivery date."""
    subject = f"Purchase order {order['number']} from {ctx.company_name}"
    body_lines = []

    def line(value: str) -> None:
        body_lines.append(value)
        if shown is not None:
            shown.line("Email body", value)

    line(f"Hello {supplier['name']},")
    line("")
    line(f"Please find purchase order {order['number']} below.")
    line("")
    for row in priced:
        if shown is not None:
            rate, amount = shown.unit_price(row["rate"]), shown.amount(row["amount"])
        else:
            rate, amount = fmt_rate(row["rate"], ctx.currency), fmt(row["amount"], ctx.currency)
        line(f"  {fmt_qty(row['quantity'])} x {row['item']} @ {rate} = {amount}")
    line("")
    total = shown.amount(order["total"]) if shown is not None else fmt(order["total"], ctx.currency)
    line(f"Total: {total} {ctx.currency}")
    line(f"Delivery by: {order['delivery_date']:%d %b %Y}")
    line("")
    line(f"Thank you, {ctx.company_name}")
    return subject, "\n".join(body_lines)


@dataclass
class MailPlan:
    """Everything the card shows and the commit queues, worked out from the
    books: the card shows it, the read set names its rows, and the commit
    queues exactly it (recomputed under the commit's locks)."""
    order: dict
    supplier: dict
    priced: list[dict]
    smtp_ok: bool
    sender: outbox.SenderSnapshot | None
    folder_ok: bool
    pdf: dict | None = None


def _render_pdf(ctx: Ctx, order: dict) -> dict:
    """The order's PDF through the hub: its bytes as base64 text (only plain
    data crosses into the card's token), with the name, size and sha256 the
    card shows. Rendered in memory; stored only by the commit."""
    model = DocumentModel.model_validate(od.order_model(ctx, order))
    payload, inputs = render_pdf(model, branding(ctx))
    return {"pdf": base64.b64encode(payload).decode("ascii"), "name": pdf_name(model),
            "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest(),
            "template": inputs["template"], "fpdf2": inputs["fpdf2"],
            "font": inputs["font"], "document": inputs["document"]}


def _pdf_row(sh: Shown, pdf: dict) -> None:
    """The card's PDF row: its name, size and the first 12 of its sha256."""
    sh.line("PDF", f"{pdf['name']} ({_fmt_size(pdf['size'])}, PDF, sha {pdf['sha256'][:12]}...)")


def _store_pdf(ctx: Ctx, pdf: dict, voucher_type: str, voucher_id: str) -> outbox.Attachment:
    """Store the rendered PDF with its render inputs and bind it as the
    mail's part: the same bytes for the same document reuse the row, and the
    outbox refuses any sha256 but the approved one."""
    data = base64.b64decode(pdf["pdf"])
    fid = core_files.put(ctx, data, "application/pdf", (voucher_type, voucher_id), render_inputs={
        "template": pdf["template"], "fpdf2": pdf["fpdf2"], "font": pdf["font"],
        "document": pdf["document"]})
    return outbox.Attachment(file_id=fid, name=pdf["name"], sha256=pdf["sha256"])


def _plan(ctx: Ctx, said: str, attach_pdf: bool = True) -> MailPlan:
    """The order's message: the order must exist and never be cancelled, the
    supplier must have an email address, and mail must be set up (the SMTP
    path, or the folder connector). With `attach_pdf`, its PDF goes along,
    rendered in memory (stored only by the commit)."""
    order = pg.find_order(ctx, said)
    if order["status"] == "cancelled":
        raise Refusal(f"{order['number']} is cancelled, so it can't be emailed.", "order_cancelled")
    supplier = dict(ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id,
        m.party.c.id == order["supplier_id"])).mappings().one())
    if not supplier["email"]:
        raise Refusal(f"{supplier['name']} has no email address on file.", "email_missing",
                      next_action="change_supplier")
    smtp_ok, sender, folder_ok = outbox.mail_state(ctx)
    if not ((smtp_ok and sender is not None) or folder_ok):
        raise _mail_not_set_up(ctx, smtp_ok, sender)
    priced = od.priced_lines(ctx, order)
    pdf = _render_pdf(ctx, order) if attach_pdf else None
    return MailPlan(order, supplier, priced, smtp_ok, sender, folder_ok, pdf)


class EmailPurchaseOrder(Input):
    order: str = Field(description="The purchase order number, e.g. PO-2026-00001.", max_length=30)
    attach_pdf: bool = Field(default=True,
                             description="Attach the order's PDF to the mail. "
                                         "false only if the person asked to send without it.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Sending a purchase order posts nothing to the books."""
        return True


def preview_email_order(ctx: Ctx, inp: EmailPurchaseOrder) -> Preview:
    plan = _plan(ctx, inp.order, inp.attach_pdf)
    order, supplier = plan.order, plan.supplier
    sh = Shown(ctx.currency)
    sh.line("To", supplier["email"])
    order_email(supplier, order, plan.priced, ctx, shown=sh)
    if plan.pdf is not None:
        _pdf_row(sh, plan.pdf)
    if outbox.never_sent(ctx.conn, plan.sender if plan.smtp_ok else None):
        unmarked = " The order is not marked sent." if order["sent_at"] is None else ""
        sh.line("Note", "This mail will not be sent: these books have no email sender. "
                        f"{outbox.way_to_email(ctx.conn, 'email it again')}.{unmarked}")
    elif order["sent_at"] is None:
        sh.line("Note", "This first send moves the order to sent.")
    sh.book("Nothing is posted.")
    sh.title("Email a purchase order")
    # Approval recomputes this preview under its locks and compares the card
    # digest before commit. Keep that snapshot for the final re-read.
    ctx.extra["purchases_email_order"] = (plan.smtp_ok, plan.sender, plan.folder_ok)
    token = _token(order["id"], order["number"], order["total"], order["order_date"],
                   order["delivery_date"], order["status"], order["sent_at"], order["revision"],
                   supplier["id"], supplier["name"], supplier["email"], ctx.company_name,
                   ctx.currency, plan.smtp_ok,
                   plan.sender and (plan.sender.from_address, plan.sender.from_name,
                                    plan.sender.reply_to),
                   plan.folder_ok, inp.attach_pdf,
                   *[(row["line"], row["item"], row["quantity"], row["rate"], row["amount"])
                     for row in plan.priced],
                   *((plan.pdf["name"], plan.pdf["size"], plan.pdf["sha256"])
                     if plan.pdf is not None else ("no-pdf",)))
    return Preview(sh.card(), token)


def read_set_email_order(ctx: Ctx, inp: EmailPurchaseOrder) -> list[tuple[str, str]]:
    plan = _plan(ctx, inp.order, inp.attach_pdf)
    rows = [("company", ctx.company_id), ("purchase_order", plan.order["id"]),
            ("party", plan.supplier["id"]),
            *[("purchase_order_line", row["id"]) for row in pg.order_lines(ctx, plan.order["id"])],
            *[("item", row["item_id"]) for row in pg.order_lines(ctx, plan.order["id"])],
            ("plugin_install", "email"),  # absence is bound too
            ("plugin_install", "email_folder")]  # absence is bound too
    if plan.sender is not None and plan.sender.read_entry is not None:
        rows.append(plan.sender.read_entry)
    return rows


def _email_result(number: str, to: str, not_sent: str | None) -> Result:
    """The answer for the mail: queued, or not sent with the reason and the way out."""
    text = (f"Queued purchase order {number} to {to}." if not_sent is None
            else f"Purchase order {number} to {to} is not sent: {not_sent}.")
    return Result(text, {"number": number, "to": to})


def commit_email_order(ctx: Ctx, inp: EmailPurchaseOrder, key: str) -> Result:
    plan = _plan(ctx, inp.order, inp.attach_pdf)
    approved = ctx.extra["purchases_email_order"]

    def check_mail() -> None:
        if outbox.mail_state(ctx) != approved:
            # Core rolls back the entire approval and makes a fresh card for
            # this exception, including drift after its initial digest check.
            from erpclaw_core.approvals import Changed
            raise Changed()

    check_mail()
    smtp_ok, sender, _ = approved
    use_sender = sender if smtp_ok and sender is not None else None
    subject, body = order_email(plan.supplier, plan.order, plan.priced, ctx)
    # Run after the message is built and immediately before queueing. A
    # changed approval rolls the queueing back too.
    check_mail()
    parts = ()
    if plan.pdf is not None:
        parts = (_store_pdf(ctx, plan.pdf, "purchase_order", plan.order["id"]),)
    oid = outbox.enqueue(ctx, "send_message", plan.supplier["email"], subject, body, key,
                         sender=use_sender, attachments=parts)
    # A mail these books can never send is stored as failed: it does not make the order sent.
    not_sent = outbox.not_sent_reason(ctx.conn, oid)
    if plan.order["sent_at"] is None and not_sent is None:
        ctx.conn.execute(update(order_tables.purchase_order).where(
            order_tables.purchase_order.c.company_id == ctx.company_id,
            order_tables.purchase_order.c.id == plan.order["id"]).values(sent_at=ctx.today))
        pg.recompute_status(ctx, {**plan.order, "sent_at": ctx.today})
    return _email_result(plan.order["number"], plan.supplier["email"], not_sent)


def email_order_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(m.outbox).where(
        m.outbox.c.company_id == ctx.company_id, m.outbox.c.operation_key == key,
        m.outbox.c.slot == "send_message")).mappings().first()
    if row is None:
        return None
    row = dict(row)
    head, _, _ = row["subject"].partition(" from ")
    return _email_result(head.removeprefix("Purchase order "), row["recipient"],
                         outbox.not_sent_reason(ctx.conn, row["id"]))


CONTRACT = WriteContract(
    "email_purchase_order", "purchases", "write",
    "Email a purchase order to the supplier on file.",
    EmailPurchaseOrder, preview=preview_email_order, commit=commit_email_order,
    find_by_operation_key=email_order_by_key, read_set=read_set_email_order,
    amounts=(), moves_money=False, policy_class="mails",
    no_date_reason={"en": "Sending a purchase order posts nothing to the books."})

DECLARES = {
    "tool_areas": {"email_purchase_order": ToolPlace(area="purchase_orders", place=110)},
}
CONTRACTS = [CONTRACT]

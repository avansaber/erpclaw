"""Sales' manifest declarations: the areas it owns, where its contracts sit, its number series, the documents that
may carry files, its posting types, the rights its contracts need, its due work with its two batch cards, and its
voucher types that change what a customer owes."""
from __future__ import annotations

from erpclaw_core.declarations import AreaDecl, DueBatch, DueWork, OwedSource, PostingType, ToolPlace

AREAS = [AreaDecl(key="invoices", words="invoices, credit notes, customer payments and refunds, files on a document",
                  place=10),
         AreaDecl(key="recurring", words="invoices that repeat on a schedule", place=40),
         AreaDecl(key="reminders", words="payment reminders", place=50)]

TOOL_AREAS = {
    "create_invoice": ToolPlace(area="invoices", place=10),
    "submit_invoice": ToolPlace(area="invoices", place=20),
    "cancel_invoice": ToolPlace(area="invoices", place=30),
    "list_invoices": ToolPlace(area="invoices", place=40),
    "email_invoice": ToolPlace(area="invoices", place=50),
    "apply_invoice_discount": ToolPlace(area="invoices", place=60),
    "write_off_invoice": ToolPlace(area="invoices", place=70),
    "create_credit_note": ToolPlace(area="invoices", place=80),
    "record_payment": ToolPlace(area="invoices", place=100),
    "reverse_payment": ToolPlace(area="invoices", place=110),
    "refund_customer": ToolPlace(area="invoices", place=120),
    "attach_files": ToolPlace(area="invoices", place=130),
    "list_attachments": ToolPlace(area="invoices", place=140),
    "remove_attachment": ToolPlace(area="invoices", place=150),
    "set_billing_address": ToolPlace(area="customers_items", place=40),
    "email_estimate": ToolPlace(area="quotes_orders", place=50),
    "convert_estimate": ToolPlace(area="quotes_orders", place=60),
    "create_sales_order": ToolPlace(area="quotes_orders", place=80),
    "deliver_order": ToolPlace(area="quotes_orders", place=90),
    "create_recurring_invoice": ToolPlace(area="recurring", place=10),
    "change_recurring_invoice": ToolPlace(area="recurring", place=20),
    "end_recurring_invoice": ToolPlace(area="recurring", place=30),
    "pause_recurring_invoice": ToolPlace(area="recurring", place=40),
    "resume_recurring_invoice": ToolPlace(area="recurring", place=50),
    "skip_recurring_run": ToolPlace(area="recurring", place=60),
    "list_recurring_invoices": ToolPlace(area="recurring", place=70),
    "list_due_invoices": ToolPlace(area="recurring", place=80),
    "make_due_invoices": ToolPlace(area="recurring", place=90),
    "send_due_reminders": ToolPlace(area="reminders", place=10),
    "send_payment_reminder": ToolPlace(area="reminders", place=20),
    "set_reminder_plan": ToolPlace(area="reminders", place=30),
    "stop_reminders": ToolPlace(area="reminders", place=40),
    "resume_reminders": ToolPlace(area="reminders", place=50),
    "list_due_reminders": ToolPlace(area="reminders", place=60),
    "reverse_credit_note": ToolPlace(area="invoices", place=510),
    "reverse_discount": ToolPlace(area="invoices", place=520),
    "reverse_write_off": ToolPlace(area="invoices", place=530),
    "reverse_refund": ToolPlace(area="invoices", place=540),
}

SERIES = ["INV", "CN", "PAY", "REF", "REC", "SO", "DN", "SR"]

# The documents that may carry files: an invoice and a recurring invoice (the quote is sales_quotes' own)
ATTACHMENT_TYPES = ["sales_invoice", "sales_recurring"]

POSTING_TYPES = {
    "sales_invoice": PostingType(moves="protected", label="an invoice", undo="cancel the invoice",
                                 undo_action="cancel_invoice", source="that invoice", direct_lines_move=True),
    "sales_payment": PostingType(moves="protected", label="a payment", undo="reverse the payment",
                                 undo_action="reverse_payment", source="that payment", direct_lines_move=True),
    "sales_credit_note": PostingType(moves="movable", source="that credit note"),
    "sales_delivery": PostingType(moves="movable"),
    "sales_discount": PostingType(moves="movable"),
    "sales_write_off": PostingType(moves="movable"),
    "sales_refund": PostingType(moves="movable"),
    "sales_return": PostingType(moves="protected", label="a sales return",
                                undo="deliver the goods again against the order",
                                undo_action=None),
}

RIGHTS = {"cancel_invoice": "reverse", "reverse_payment": "reverse", "write_off_invoice": "reverse",
          "reverse_credit_note": "reverse", "reverse_discount": "reverse", "reverse_write_off": "reverse",
          "reverse_refund": "reverse"}

# Recurring runs and payment reminders answer under one service; the run prepares a card for each kind with due work.
DUE_WORK = [DueWork(service="due_work",
                    batches=[DueBatch(action="make_due_invoices", gate="list_due_invoices"),
                             DueBatch(action="send_due_reminders", gate="list_due_reminders")])]

# The documents that change what a customer owes; the sales branch's own migrations widened the database's list for
# the discount, the write-off and the refund, then for the reversals of the credit note, the discount, the write-off
# and the refund.
OWED_SOURCES = [OwedSource(vtype, "receivable")
                for vtype in ("sales_invoice", "sales_invoice:reversal", "sales_payment", "sales_payment:reversal",
                              "sales_credit_note", "sales_discount", "sales_write_off", "sales_refund",
                              "sales_credit_note:reversal", "sales_discount:reversal", "sales_write_off:reversal",
                              "sales_refund:reversal")]

# The voucher type the return posts under, joined by the package init without a change there.
DECLARES = {"voucher_types": ["sales_return"]}

"""Sales plugin: invoices, payments, cancellation, and sales measures."""
from __future__ import annotations

import hashlib
import datetime as dt
import json
import re
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, WithJsonSchema, field_validator, model_serializer, model_validator
from sqlalchemy import select

from erpclaw_core import ledger, outbox
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract, inline_refs, planned_text
from erpclaw_core.declarations import AreaDecl, DocumentDecl, DueWork, ExportFile, PostingType, ToolPlace
from erpclaw_core.masters import customer_label, find_customer, find_item
from erpclaw_core.metrics import Metric, MetricResult, MetricRow
from erpclaw_core.module_registry import Joined, join_modules
from erpclaw_core.money import fmt, fmt_qty, fmt_rate, quantize, to_decimal
from erpclaw_core.periods import Period
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin, call_service
from erpclaw_core.textkey import text_key

from . import attachments as at
from . import discounts as d
from .declarations import (AREAS, ATTACHMENT_TYPES, DUE_WORK, OWED_SOURCES, POSTING_TYPES, RIGHTS, SERIES,
                           TOOL_AREAS)
from . import export_files as ef
from . import make_invoice as mi
from . import payment_services as ps
from . import quote_convert as qc
from . import recurring as rec
from . import refunds as rf
from . import reminders as rem
from . import send as em
from . import service as s
from . import stock_sales as ss
from . import tables as t
from . import writeoff as wo
from .numbers import SERVICE as VOUCHER_NUMBERS
from .open_count import OPEN_INVOICE_COUNT
from .report_reads import SERVICES as REPORT_SERVICES


# Re-exports of the moved names (a move only): every name that lived
# in this `__init__` still imports from here, so no import elsewhere changes.
from .addresses import (
    BILLING_COLUMNS,
    SetBillingAddress,
    _billing_plan,
    preview_billing_address,
    read_set_billing_address,
    _billing_result,
    commit_billing_address,
    billing_by_key,
)
from .credit_notes import (
    CreditItem,
    CreateCreditNote,
    _credit_plan,
    preview_credit_note,
    read_set_credit_note,
    _credit_result,
    commit_credit_note,
    credit_note_by_key,
)
from .invoices import (
    STATED_RATE_MAX_LIST_FACTOR,
    STATED_RATE_CEILING,
    RATE_TEXT,
    NO_TAX_NOTICE,
    TAX_IGNORED_NOTICE,
    _label,
    _no_float,
    _RATE_SHAPE,
    _rate_row_id,
    _rate_label,
    Number,
    _money,
    _card_net_discount_ccy,
    InvoiceItem,
    OfferedInvoice,
    StockInvoiceItem,
    CreateInvoice,
    _offered_invoice,
    InvoicePlan,
    _invoice_warehouse,
    _line_tax_names,
    _resolve_currency_rate,
    _resolve_invoice,
    _stock_books,
    _stock_lines,
    _invoice_email_state,
    preview_invoice,
    commit_invoice,
    _invoice_result,
    invoice_by_key,
    _period,
    read_set_invoice,
    _invoice_rows,
    _submit_stock,
    read_set_submit,
    SubmitInvoice,
    preview_submit,
    commit_submit,
    _submit_result,
    submit_by_key,
    CancelInvoice,
    _books,
    _period_warning,
    _cancel_plan,
    preview_cancel,
    read_set_cancel,
    _reversal_posting,
    _cancel_text,
    commit_cancel,
    cancel_by_key,
    ListInvoices,
    STATUS_SETS,
    list_invoices,
    _Sale,
    SOLD,
    _stored_tax,
    _books_money,
    _submitted_in,
    BASIS,
    SALES_BASIS,
    _plural,
    _sales_method,
    sales_metric,
    top_customers_metric,
    invoice_count_metric,
)
from .orders import (
    CreateSalesOrder,
    _order_plan,
    preview_sales_order,
    read_set_sales_order,
    _order_result,
    commit_sales_order,
    sales_order_by_key,
    DeliveryItem,
    DeliverOrder,
    _delivery_plan,
    preview_delivery,
    read_set_delivery,
    _delivery_result,
    commit_delivery,
    delivery_by_key,
)
from .payments import (
    RecordPayment,
    _payment_plan,
    _opening_label,
    preview_payment,
    read_set_payment,
    _payment_text,
    commit_payment,
    payment_by_key,
    ReversePayment,
    _reverse_plan,
    preview_reverse_payment,
    read_set_reverse_payment,
    _reverse_text,
    commit_reverse_payment,
    reverse_by_key,
)


# ---------------------------------------------------------------- registration by module
# The core's join imports each module of this package in name order, as `erpclaw_reports` finds its builders
# (`erpclaw_reports/__init__.py`), and hands over the CONTRACTS, SERVICES and METRICS each module gives and its
# DECLARES dict. Today's contracts, metrics and services keep their place and order below, picked by name; what a
# module gives beyond them joins after them, so a new module registers without a change here. The recurring runs
# and the reminders give one due-work service under one name, registered once (`rem.SERVICES`), so the join
# leaves that name out.
_PARTS = ("CONTRACTS", "SERVICES", "METRICS")
_SHARED_SERVICES = frozenset({rem.DUE_WORK.name})

# Today's manifest declarations; the modules' DECLARES join them key by key.
_BASE_USES = (["sales_quotes.get_estimate", "sales_quotes.mark_ordered", "sales_quotes.invoice_estimate",
               "sales_quotes.reopen_estimate", "sales_documents.render_pdf?"]
              # optional: sales loads, and sells services, without the stock plugin (a stock item then gets the
              # planned reply)
              + [f"stock.{name}?" for name in ("choose_warehouse", "preview_issue", "issue",
                                                "preview_return", "return_in", "returnable",
                                                "preview_reverse", "reverse_movements", "voucher_serials")]
              + ["tax.compute?", "tax.store?", "tax.remove_unposted?", "tax.rates_by_id?", "tax.stored_lines?",
                 "tax.stored_lines_batch?", "tax.exempt_row?", "tax.item_rows?", "tax.choices_on?", "currency.lookup_rate?",
                 "currency.convert?",
                 "bank.default_account?", "bank.unlink_voucher?", "projects.open_jobs?",
                 "payments.preview_switch_off_link?", "payments.switch_off_link?", "payments.document_undone?", "payments.pay_link_note?",
                 "transactions.move_journals?", "fixed_assets.disposals_of_posting?"])
_BASE_VOUCHER_TYPES = ["sales_invoice", "sales_payment", "sales_delivery", "sales_credit_note", "sales_discount",
                       "sales_write_off", "sales_refund"]
_BASE_CONTRACT_EFFECTS = {
    "create_invoice": "write", "submit_invoice": "write", "record_payment": "write",
    "cancel_invoice": "write", "reverse_payment": "write", "create_sales_order": "write",
    "deliver_order": "write", "create_credit_note": "write", "apply_invoice_discount": "write",
    "write_off_invoice": "write", "refund_customer": "write", "email_invoice": "write",
    "convert_estimate": "write", "list_invoices": "read",
    "attach_files": "write", "remove_attachment": "write", "list_attachments": "read",
    "email_estimate": "write", "set_billing_address": "write",
    "create_recurring_invoice": "write", "change_recurring_invoice": "write",
    "pause_recurring_invoice": "write", "resume_recurring_invoice": "write",
    "end_recurring_invoice": "write", "skip_recurring_run": "write",
    "list_recurring_invoices": "read", "list_due_invoices": "read",
    "make_due_invoices": "write",
    "set_reminder_plan": "write", "stop_reminders": "write", "resume_reminders": "write",
    "list_due_reminders": "read", "send_due_reminders": "write",
    "send_payment_reminder": "write"}

# The writes whose card states its approval amount in the books currency; the modules' own lists follow.
APPROVAL_AMOUNTS = ["create_invoice", "submit_invoice", "cancel_invoice", "record_payment", "reverse_payment",
                    "deliver_order", "create_credit_note", "apply_invoice_discount", "write_off_invoice",
                    "refund_customer", "convert_estimate", "make_due_invoices", "request_deposit",
                    "reverse_credit_note", "reverse_discount", "reverse_write_off", "reverse_refund"]

# The declarations keys a module's DECLARES may give: the lists are joined, each entry once (an area by its key, a
# document by its kind, a due-work kind by its service); the maps are merged, each name once.
_LISTS = {"uses": None, "areas": "key", "documents": "kind", "due_work": "service", "attachment_types": None,
          "approval_amounts": None, "series": None, "voucher_types": None}
_MAPS = ("tool_areas", "rights", "posting_types")
_BASE_DECLARED = {"uses": _BASE_USES, "areas": AREAS, "documents": [], "due_work": DUE_WORK,
                  "attachment_types": ATTACHMENT_TYPES, "approval_amounts": APPROVAL_AMOUNTS, "series": SERIES,
                  "voucher_types": _BASE_VOUCHER_TYPES, "tool_areas": TOOL_AREAS, "rights": RIGHTS,
                  "posting_types": POSTING_TYPES}
# The manifest's own type of each declared entry: a module may give it as any object with the same fields.
_ENTRY_TYPES = {"areas": AreaDecl, "documents": DocumentDecl, "due_work": DueWork, "tool_areas": ToolPlace,
                "posting_types": PostingType}


def _entry(key: str, value):
    """A declared entry in the manifest's own type for its key."""
    kind = _ENTRY_TYPES.get(key)
    if kind is None or isinstance(value, kind):
        return value
    return kind.model_validate(value, from_attributes=True)


def _joined_list(key: str, base: list, declares: dict) -> list:
    """The base list with the modules' entries of the key; an entry given twice is an import error."""
    joined = list(base)
    ident = _LISTS[key]
    seen = {getattr(entry, ident) if ident else entry for entry in joined}
    for entry in declares.get(key, ()):
        entry = _entry(key, entry)
        name = getattr(entry, ident) if ident else entry
        if name in seen:
            raise ImportError(f"sales: {key} {name!r} is declared a second time")
        seen.add(name)
        joined.append(entry)
    return joined


def _joined_map(key: str, base: dict, declares: dict) -> dict:
    """The base map with the modules' entries of the key; a name given twice is an import error."""
    joined = dict(base)
    for name, value in declares.get(key, {}).items():
        if name in joined:
            raise ImportError(f"sales: {key} {name!r} is declared a second time")
        joined[name] = _entry(key, value)
    return joined


def _joined_parts(base: list, found: list, part: str) -> list:
    """Today's entries of a part, then each other entry the modules give. An entry today's list holds keeps its
    place; another entry under a name already registered is an import error."""
    joined = list(base)
    placed: dict = {}
    for entry in joined:
        if entry.name in placed:
            raise ImportError(f"sales: {part} {entry.name!r} is registered a second time")
        placed[entry.name] = entry
    for entry in found:
        if entry.name in placed:
            if placed[entry.name] is not entry:
                raise ImportError(f"sales: {part} {entry.name!r} is registered a second time")
            continue
        placed[entry.name] = entry
        joined.append(entry)
    return joined


def _collect(gathered: Joined | None = None) -> dict:
    """Today's contracts, metrics, services and declarations, joined with what each module of the package gives.

    A module's contract or service that today's registration already names keeps today's place; each other one
    follows today's, in module name order. The DECLARES keys that are manifest fields join today's values; a key
    given twice for one name is an import error.
    """
    joined = gathered if gathered is not None else join_modules(
        "erpclaw_sales", registered=_SHARED_SERVICES, parts=_PARTS)
    by_name = {c.name: c for c in joined.contracts}
    metrics_by_name = {mt.name: mt for mt in joined.parts.get("METRICS", ())}
    contracts = _joined_parts([
        by_name["create_invoice"],
        by_name["submit_invoice"],
        by_name["record_payment"],
        by_name["cancel_invoice"],
        by_name["reverse_payment"],
        by_name["create_sales_order"],
        by_name["deliver_order"],
        by_name["create_credit_note"],
        d.CONTRACT,
        wo.CONTRACT,
        rf.CONTRACT,
        em.CONTRACT,
        em.ESTIMATE_CONTRACT,
        by_name["set_billing_address"],
        qc.CONTRACT,
        *at.CONTRACTS,
        by_name["list_invoices"],
        *rec.CONTRACTS,
        *rem.CONTRACTS,
    ], joined.contracts, "contract")
    metrics = _joined_parts([
        metrics_by_name["sales"],
        metrics_by_name["top_customers"],
        metrics_by_name["invoice_count"],
        OPEN_INVOICE_COUNT,
    ], list(metrics_by_name.values()), "metric")
    services = _joined_parts([*REPORT_SERVICES, s.INVOICE_TAX, s.SALE_TOTALS, *rem.SERVICES, rec.RECURRING_TAXES, VOUCHER_NUMBERS,
                              mi.PREVIEW_MAKE_INVOICE, mi.MAKE_INVOICE, mi.INVOICE_STATE, *ps.SERVICES],
                             joined.services, "service")
    effects = dict(_BASE_CONTRACT_EFFECTS)
    for contract in contracts:
        effects.setdefault(contract.name, contract.effect)
    declared = {key: _joined_list(key, _BASE_DECLARED[key], joined.declares) for key in _LISTS}
    declared.update({key: _joined_map(key, _BASE_DECLARED[key], joined.declares) for key in _MAPS})
    return {"contracts": contracts, "metrics": metrics, "services": services, "contract_effects": effects,
            **declared}


_COLLECTED = _collect()


def _manifest(collected: dict) -> Manifest:
    return Manifest(
        name="sales", version="0.0.6", publisher=PUBLISHER, distribution="erpclaw-sales", licence="GPL-3.0-only",
        source=Source(repository="workspace", commit="workspace"), engine=">=0.0.2", after_core_revision="0019",
        depends={"sales_quotes": ">=0.0.1"}, conflicts=[],
        owned_tables=["customer_opening_allocation", "sales_invoice", "sales_invoice_line", "sales_payment",
                      "sales_payment_allocation",
                      "sales_invoice_discount", "sales_write_off", "sales_refund", "sales_refund_allocation",
                      "sales_recurring", "sales_recurring_line", "sales_recurring_run",
                      "sales_reminder_plan", "sales_reminder_stop", "sales_reminder",
                      "sales_customer_address", "sales_invoice_deposit",
                      *[tbl.name for tbl in t.STOCK_TABLES]],
        contracts=collected["contract_effects"],
        calls=[], slots={},
        voucher_types=collected["voucher_types"],
        attachment_types=collected["attachment_types"],
        owed_sources=OWED_SOURCES,
        capabilities=Capabilities(network=[], files=[]),
        metrics=[mt.name for mt in collected["metrics"]],
        uses=collected["uses"],
        # the daily timer's one read: recurring runs and payment reminders under the same name (the combined
        # due_work service; with no reminder due it answers exactly the recurring runs)
        services=[ServiceDecl(name=sv.name, effect=sv.effect) for sv in collected["services"]],
        planned_areas=["planned.sales"],
        plugin_contract="plugin/6", tier="default", open_work="draft_invoices", areas=collected["areas"],
        tool_areas=collected["tool_areas"], series=collected["series"], posting_types=collected["posting_types"], rights=collected["rights"],
        due_work=collected["due_work"], documents=collected["documents"],
        approval_amounts=collected["approval_amounts"],
        export_files=["invoices.csv", "invoice_lines.csv", "payments.csv", "allocations.csv"],
    )


def _plugin(manifest: Manifest, collected: dict) -> Plugin:
    return Plugin(
        manifest=manifest, kind="business-module",
        contracts=collected["contracts"],
        metrics=collected["metrics"],
        services=collected["services"],
        exports=[ExportFile("invoices", "invoices.csv", 60, ef._invoices),
                 ExportFile("invoices", "invoice_lines.csv", 61, ef._invoice_lines),
                 ExportFile("payments", "payments.csv", 70, ef._payments),
                 ExportFile("payments", "allocations.csv", 71, ef._allocations)],
    )


MANIFEST = _manifest(_COLLECTED)
PLUGIN = _plugin(MANIFEST, _COLLECTED)
PLUGIN.title, PLUGIN.adds, PLUGIN.sends = "Sales", "Invoices, payments, sales orders, deliveries and credit notes.", ""

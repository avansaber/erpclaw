"""Doubles for the posting services behind the bank line entry card.

The card calls eight services of the plugins that own each entry: a journal
entry, a transfer, a customer payment and a supplier payment, each with a
preview and a make. These doubles stand in for them in the card's tests:
they take and return the same shapes and run the same checks and writes
through the owners' own code, so the card's tests play the full path.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core import supplier_payments
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import Money, Service, ServiceModel
from erpclaw_core.money import quantize
from erpclaw_core.numbering import next_number
from erpclaw_core.payable_tables import (
    supplier_payable,
    supplier_payment,
    supplier_payment_allocation,
)
from erpclaw_core.plugins import REGISTRY

from erpclaw_bank import line_entry
from erpclaw_journal.journal import (
    JournalLine,
    RecordJournal,
    _resolve as journal_resolve,
    commit_journal,
    read_set_journal,
)
from erpclaw_sales import RecordPayment, preview_payment, read_set_payment
from erpclaw_sales import service as sales_service
from erpclaw_transfer.transfer import RecordTransfer, _plan as transfer_plan, commit_transfer


class JournalServiceLine(ServiceModel):
    account_id: str
    debit: Money | None = None
    credit: Money | None = None


class JournalEntryIn(ServiceModel):
    date: date
    memo: str = ""
    lines: list[JournalServiceLine] = Field(min_length=2, max_length=20)


class PreviewLine(ServiceModel):
    account_number: str
    account_name: str
    debit: str
    credit: str
    party: str | None = None


class CardFigure(ServiceModel):
    value: str
    kind: str = "amount"


class CardRow(ServiceModel):
    label: str
    value: str
    figures: list[CardFigure] = []


class JournalPreviewOut(ServiceModel):
    lines: list[PreviewLine]
    read_set: list[list[str]]


class JournalMakeOut(ServiceModel):
    number: str
    lines: list[PreviewLine]


class TransferIn(ServiceModel):
    source_id: str
    destination_id: str
    amount: Money
    date: date
    memo: str = ""


class CustomerPaymentIn(ServiceModel):
    customer_id: str
    amount: Money
    date: date
    account_id: str
    mode: Literal["invoice", "oldest_first", "on_account"]
    invoice: str | None = None
    method: str = ""
    reference: str = ""


class CustomerAllocation(ServiceModel):
    invoice: str
    amount: str


class CustomerPreviewOut(ServiceModel):
    card_rows: list[CardRow]
    lines: list[PreviewLine]
    read_set: list[list[str]]
    allocations: list[CustomerAllocation] = []
    unallocated: str = "0.00"
    possible_repeats: list[str] = []


class CustomerMakeOut(ServiceModel):
    payment_id: str
    number: str
    allocations: list[CustomerAllocation]
    unallocated: str
    lines: list[PreviewLine]


class SupplierPaymentIn(ServiceModel):
    supplier_id: str
    account_id: str
    amount: Money
    date: date
    reference: str = ""


class SupplierPreviewOut(ServiceModel):
    card_rows: list[CardRow]
    lines: list[PreviewLine]
    read_set: list[list[str]]


class SupplierMakeOut(ServiceModel):
    id: str
    number: str
    lines: list[PreviewLine]


def _account_by_id(ctx: Ctx, account_id: str) -> dict:
    row = ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.id == account_id)).mappings().first()
    if row is None:
        raise Refusal("I can't find that account in these books.", "account_unknown")
    return dict(row)


def _party_by_id(ctx: Ctx, party_id: str) -> dict:
    row = ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == party_id)).mappings().first()
    if row is None:
        raise Refusal("I can't find that party in these books.", "party_unknown")
    return dict(row)


def _check_books_currency(ctx: Ctx, money: Money) -> None:
    if money.currency != ctx.currency:
        raise Refusal(f"Those lines are in {money.currency}, not in {ctx.currency}.",
                      "currency_mismatch")


def _card_rows(card) -> list[dict]:
    rows = []
    for index, (label, text) in enumerate(card.lines):
        figures = [{"value": a.value, "kind": a.kind} for a in card.amounts
                   if a.where == "lines" and a.index == index]
        rows.append({"label": label, "value": text, "figures": figures})
    return rows


def _read_pairs(rows: list[tuple[str, str]]) -> list[list[str]]:
    return [[table, key] for table, key in rows]


def _line_amounts(ln) -> tuple[str, str]:
    debit = ln.functional_debit if ln.functional_debit is not None else ln.debit
    credit = ln.functional_credit if ln.functional_credit is not None else ln.credit
    return format(debit, "f"), format(credit, "f")


def _journal_record(ctx: Ctx, inp: JournalEntryIn) -> RecordJournal:
    rec_lines = []
    for ln in inp.lines:
        if ln.debit is not None:
            _check_books_currency(ctx, ln.debit)
        if ln.credit is not None:
            _check_books_currency(ctx, ln.credit)
        number = _account_by_id(ctx, ln.account_id)["number"]
        rec_lines.append(JournalLine(
            account=number,
            debit=format(ln.debit.value, "f") if ln.debit is not None else None,
            credit=format(ln.credit.value, "f") if ln.credit is not None else None))
    return RecordJournal(date=inp.date, memo=inp.memo or None, lines=rec_lines)


def _journal_lines(ctx: Ctx, rec: RecordJournal) -> list[dict]:
    plan = journal_resolve(ctx, rec)
    return [{"account_number": acc["number"], "account_name": acc["name"],
             "debit": format(ln.debit, "f"), "credit": format(ln.credit, "f"), "party": None}
            for acc, ln in zip(plan.accounts, plan.posting)]


def preview_entry(ctx: Ctx, inp: JournalEntryIn) -> dict:
    rec = _journal_record(ctx, inp)
    return {"lines": _journal_lines(ctx, rec),
            "read_set": _read_pairs(read_set_journal(ctx, rec))}


def make_entry(ctx: Ctx, inp: JournalEntryIn) -> dict:
    rec = _journal_record(ctx, inp)
    result = commit_journal(ctx, rec, None)
    return {"number": result.data["number"], "lines": _journal_lines(ctx, rec)}


def _transfer_record(ctx: Ctx, inp: TransferIn) -> RecordTransfer:
    _check_books_currency(ctx, inp.amount)
    return RecordTransfer(source=_account_by_id(ctx, inp.source_id)["number"],
                          destination=_account_by_id(ctx, inp.destination_id)["number"],
                          amount=format(inp.amount.value, "f"), date=inp.date)


def _transfer_lines(ctx: Ctx, rec: RecordTransfer) -> tuple[list[dict], list[tuple[str, str]]]:
    plan = transfer_plan(ctx, rec)
    lines = [
        {"account_number": plan.destination["number"], "account_name": plan.destination["name"],
         "debit": format(plan.amount, "f"), "credit": format(Decimal(0), "f"), "party": None},
        {"account_number": plan.source["number"], "account_name": plan.source["name"],
         "debit": format(Decimal(0), "f"), "credit": format(plan.amount, "f"), "party": None}]
    read_set = [("company", ctx.company_id), ("fiscal_period", plan.period_id),
                ("account", plan.source["id"]), ("account", plan.destination["id"])]
    return lines, read_set


def preview_transfer(ctx: Ctx, inp: TransferIn) -> dict:
    rec = _transfer_record(ctx, inp)
    lines, read_set = _transfer_lines(ctx, rec)
    return {"lines": lines, "read_set": _read_pairs(read_set)}


def make_transfer(ctx: Ctx, inp: TransferIn) -> dict:
    rec = _transfer_record(ctx, inp)
    result = commit_transfer(ctx, rec, None)
    lines, _ = _transfer_lines(ctx, rec)
    return {"number": result.data["number"], "lines": lines}


def _customer_plan(ctx: Ctx, inp: CustomerPaymentIn):
    cust = _party_by_id(ctx, inp.customer_id)
    if cust["kind"] != "customer":
        raise Refusal("I can't find that customer in these books.", "customer_unknown")
    bank = _account_by_id(ctx, inp.account_id)
    label = f"{bank['number']} {bank['name']}"
    amount_text = format(inp.amount.value, "f")
    invoice = None
    if inp.mode == "invoice":
        invoice = sales_service.find_invoice(ctx, inp.invoice or "")
    elif inp.mode != "oldest_first":
        raise Refusal(f"Mode {inp.mode} is not supported here.", "mode_unsupported")
    return sales_service.plan_payment(
        ctx, cust, amount_text, inp.date, invoice=invoice,
        oldest_first=inp.mode == "oldest_first", account=label,
        method=inp.method or None, reference=inp.reference or None)


def _customer_record(inp: CustomerPaymentIn, cust: dict, label: str, invoice) -> RecordPayment:
    return RecordPayment(
        customer=cust["name"], amount=Decimal(format(inp.amount.value, "f")), date=inp.date,
        account=label, method=inp.method or None, reference=inp.reference or None,
        invoice=invoice["number"] if invoice else None, oldest_first=inp.mode == "oldest_first")


def _sales_lines(plan) -> list[dict]:
    by_id = {plan.bank["id"]: plan.bank, plan.receivable["id"]: plan.receivable}
    if plan.exchange is not None:
        by_id[plan.exchange["id"]] = plan.exchange
    out = []
    for ln in plan.posting_lines():
        acc = by_id.get(ln.account_id, plan.bank)
        debit, credit = _line_amounts(ln)
        out.append({"account_number": acc["number"], "account_name": acc["name"],
                    "debit": debit, "credit": credit,
                    "party": plan.customer["name"] if ln.party_id else None})
    return out


def _customer_allocations(plan) -> list[dict]:
    return [{"invoice": inv["number"], "amount": format(amt, "f")}
            for inv, amt in plan.allocations]


def preview_customer_payment(ctx: Ctx, inp: CustomerPaymentIn) -> dict:
    cust = _party_by_id(ctx, inp.customer_id)
    bank = _account_by_id(ctx, inp.account_id)
    label = f"{bank['number']} {bank['name']}"
    plan = _customer_plan(ctx, inp)
    invoice = sales_service.find_invoice(ctx, inp.invoice or "") if inp.mode == "invoice" else None
    card = preview_payment(ctx, _customer_record(inp, cust, label, invoice)).card
    return {"card_rows": _card_rows(card), "lines": _sales_lines(plan),
            "read_set": _read_pairs(
                read_set_payment(ctx, _customer_record(inp, cust, label, invoice))),
            "allocations": _customer_allocations(plan),
            "unallocated": format(plan.unallocated, "f"),
            "possible_repeats": [d["number"] for d in plan.duplicates]}


def make_customer_payment(ctx: Ctx, inp: CustomerPaymentIn) -> dict:
    plan = _customer_plan(ctx, inp)
    made = sales_service.record_payment(ctx, plan, None)
    return {"payment_id": made["id"], "number": made["number"],
            "allocations": _customer_allocations(plan),
            "unallocated": format(plan.unallocated, "f"), "lines": _sales_lines(plan)}


def _supplier_plan(ctx: Ctx, inp: SupplierPaymentIn):
    return supplier_payments.plan_payment(ctx, supplier_payments.PaySupplier(
        inp.supplier_id, inp.account_id, format(inp.amount.value, "f"), inp.date))


def _supplier_lines(plan) -> list[dict]:
    by_id = {plan.payable["id"]: plan.payable, plan.bank["id"]: plan.bank}
    if plan.exchange is not None:
        by_id[plan.exchange["id"]] = plan.exchange
    out = []
    for ln in plan.posting_lines():
        acc = by_id.get(ln.account_id, plan.payable if ln.party_id else plan.bank)
        debit, credit = _line_amounts(ln)
        out.append({"account_number": acc["number"], "account_name": acc["name"],
                    "debit": debit, "credit": credit,
                    "party": plan.supplier["name"] if ln.party_id else None})
    return out


def preview_supplier_payment(ctx: Ctx, inp: SupplierPaymentIn) -> dict:
    plan = _supplier_plan(ctx, inp)
    card = supplier_payments._preview_plan(ctx, plan).card
    return {"card_rows": _card_rows(card), "lines": _supplier_lines(plan),
            "read_set": _read_pairs(list(plan.read_set))}


def make_supplier_payment(ctx: Ctx, inp: SupplierPaymentIn) -> dict:
    plan = _supplier_plan(ctx, inp)
    payment_id = new_id()
    number = next_number(ctx, "SPAY", inp.date)
    pay_currency = plan.currency or ctx.currency
    zero = quantize(Decimal(0), ctx.currency)
    zero_foreign = quantize(Decimal(0), pay_currency)
    rate_value = Decimal(plan.rate_spelling) if plan.rate_spelling is not None else None
    functional_amount = plan.functional_amount if plan.functional_amount is not None else plan.amount
    ctx.conn.execute(supplier_payment.insert().values(
        id=payment_id, company_id=ctx.company_id, number=number,
        supplier_id=plan.supplier["id"], posting_date=inp.date, currency=pay_currency,
        amount=plan.amount, unallocated=zero_foreign, account_id=plan.bank["id"],
        status="posted", operation_key=None, created_at=now(),
        rate=rate_value, functional_currency=ctx.currency, functional_amount=functional_amount,
        functional_outstanding=zero))
    for allocation in plan.allocations:
        item = allocation.item
        blocal = allocation.functional_amount if allocation.functional_amount is not None \
            else allocation.amount
        functional_after = allocation.functional_outstanding_after \
            if allocation.functional_outstanding_after is not None else allocation.outstanding_after
        ctx.conn.execute(supplier_payment_allocation.insert().values(
            id=new_id(), company_id=ctx.company_id, payment_id=payment_id, payable_id=item.id,
            currency=pay_currency, amount=allocation.amount, functional_amount=blocal))
        item_currency = getattr(item, "currency", "") or pay_currency or ctx.currency
        original_functional = getattr(item, "functional_outstanding", None)
        where = [supplier_payable.c.company_id == ctx.company_id, supplier_payable.c.id == item.id,
                 supplier_payable.c.supplier_id == plan.supplier["id"],
                 supplier_payable.c.currency == item_currency,
                 supplier_payable.c.source_type == item.source_type,
                 supplier_payable.c.source_id == item.source_id,
                 supplier_payable.c.status == "open", supplier_payable.c.amount == item.original_amount,
                 supplier_payable.c.outstanding == item.outstanding]
        if original_functional is not None:
            where.append(supplier_payable.c.functional_outstanding == original_functional)
        changed = ctx.conn.execute(supplier_payable.update().where(*where).values(
            outstanding=allocation.outstanding_after, functional_outstanding=functional_after,
            status="paid" if allocation.outstanding_after == 0 else "open"))
        if changed.rowcount != 1:
            raise Refusal("A delivery changed while the supplier payment was being saved; nothing was saved.",
                          "conflict")
    posted = ledger.post(ctx, inp.date, supplier_payments.PAYMENT, payment_id,
                         plan.posting_lines(), operation_key=None)
    audit(ctx, "pay_supplier", supplier_payments.PAYMENT, payment_id,
          detail={"number": number, "amount": str(plan.amount), "posting_id": posted.posting_id,
                  "caller": "bank"})
    return {"id": payment_id, "number": number, "lines": _supplier_lines(plan)}


DOUBLES = {
    "journal.preview_entry": Service("preview_entry", "read", JournalEntryIn, JournalPreviewOut,
                                     preview_entry),
    "journal.make_entry": Service("make_entry", "write", JournalEntryIn, JournalMakeOut, make_entry),
    "transfer.preview_transfer": Service("preview_transfer", "read", TransferIn, JournalPreviewOut,
                                         preview_transfer),
    "transfer.make_transfer": Service("make_transfer", "write", TransferIn, JournalMakeOut,
                                      make_transfer),
    "sales.preview_customer_payment": Service("preview_customer_payment", "read", CustomerPaymentIn,
                                              CustomerPreviewOut, preview_customer_payment),
    "sales.make_customer_payment": Service("make_customer_payment", "write", CustomerPaymentIn,
                                           CustomerMakeOut, make_customer_payment),
    "core.preview_supplier_payment": Service("preview_supplier_payment", "read", SupplierPaymentIn,
                                             SupplierPreviewOut, preview_supplier_payment),
    "core.make_supplier_payment": Service("make_supplier_payment", "write", SupplierPaymentIn,
                                          SupplierMakeOut, make_supplier_payment),
}


def plant_services(monkeypatch) -> None:
    """Register the card and the doubles, with the uses the card declares, for one test."""
    from erpclaw_core import approval_scope

    contract = line_entry.POST_LINE_ENTRY_CONTRACT
    monkeypatch.setitem(REGISTRY.contracts, contract.name, contract)
    monkeypatch.setitem(REGISTRY.contract_plugin, contract.name, "bank")
    # The loader wraps each contract's commit while loading a plugin; this
    # card is registered after load, so it takes the same frame here.
    monkeypatch.setattr(contract, "commit", approval_scope._wrap_contract(
        contract.commit, "bank", contract.name, "commit"))
    bank = REGISTRY.plugins["bank"]
    monkeypatch.setitem(REGISTRY.plugins, "bank", replace(
        bank, manifest=bank.manifest.model_copy(update={"uses": list(line_entry.DECLARES["uses"])})))
    for name, svc in DOUBLES.items():
        monkeypatch.setitem(REGISTRY.services, name, svc)


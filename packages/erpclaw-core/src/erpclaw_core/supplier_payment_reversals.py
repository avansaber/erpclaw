"""Whole supplier-payment reversal behind its exact Core approval.

Resolved stored identities only. Allocations and original postings remain
immutable; Core owns the locks, effect savepoint, outcome and retry handling.
The public contract resolves owner numbers; this module issues no commit authority.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
import hmac
import json

from sqlalchemy import select

from . import approvals, integration, ledger, models as m, supplier_payments as payment
from .common import Ctx, Refusal, audit
from .contracts import Amount, ApprovalNeeds, Preview, Result, Shown
from .money import fmt, quantize, to_decimal
from .payable_tables import supplier_payable, supplier_payment, supplier_payment_allocation

NAME = "reverse_supplier_payment"
PAYMENT = payment.PAYMENT


@dataclass(frozen=True)
class ReverseSupplierPayment:
    payment_id: str
    reversal_date: date
    reason: str | None = None
    filled: tuple = field(default=())


@dataclass(frozen=True)
class Release:
    allocation: dict
    item: dict
    amount: Decimal
    before: Decimal
    after: Decimal
    functional_amount: Decimal | None = None
    functional_before: Decimal | None = None
    functional_after: Decimal | None = None


@dataclass(frozen=True)
class ReversalPlan:
    request: ReverseSupplierPayment
    payment: dict
    supplier: dict
    original: dict
    mirror: tuple[ledger.Line, ...]
    releases: tuple[Release, ...]
    amount: Decimal
    accounts: dict[str, dict]
    original_period: dict
    reversal_period: dict
    read_set: tuple[tuple[str, str], ...]
    mode: str
    external: str | None
    codes: dict[str, str]
    currency: str = ""
    rate_spelling: str | None = None
    rate_date: date | None = None
    custom_rate: bool = False
    functional_amount: Decimal | None = None


def _bad(message="The payment's stored posting, allocations and delivery balances do not agree."):
    return Refusal(message, "payment_reversal_source")


def _one(ctx, table, key):
    row = ctx.conn.execute(select(table).where(table.c.company_id == ctx.company_id,
                                              table.c.id == key)).mappings().first()
    if row is None or row["id"] != key or row["company_id"] != ctx.company_id:
        raise _bad("A record needed to reverse this payment is missing from these books.")
    return dict(row)


def _header(ctx, row, supplier_id=None):
    pay_currency = row.get("currency", ctx.currency) or ctx.currency
    if (row["company_id"] != ctx.company_id
            or row["status"] not in ("posted", "reversed")
            or (supplier_id is not None and row["supplier_id"] != supplier_id)
            or payment._amount(ctx, row["unallocated"], positive=False, currency=pay_currency) != 0):
        raise _bad()
    payment._id(row["id"])
    payment._date(row["posting_date"])
    payment._amount(ctx, row["amount"], currency=pay_currency)
    payment._amount(ctx, row.get("functional_amount", row["amount"]), positive=True, currency=ctx.currency)
    payment._amount(ctx, row.get("functional_outstanding", 0), positive=False, currency=ctx.currency)


def _posting(ctx, kind, key, day, dependencies):
    original = ledger.posting_for_voucher(ctx, kind, key)
    if (original["company_id"] != ctx.company_id or original["voucher_type"] != kind
            or original["voucher_id"] != key or original["posting_date"] != day
            or original["reverses_posting_id"] is not None):
        raise _bad()
    rows = payment._rows(ctx, select(m.ledger_entry).where(m.ledger_entry.c.company_id == ctx.company_id,
        m.ledger_entry.c.posting_id == original["id"]).order_by(m.ledger_entry.c.line_no),
        payment.MAX_SOURCE_LINES, "original posting lines")
    if (len(rows) < 2 or len({r["id"] for r in rows}) != len(rows)
            or any(r["company_id"] != ctx.company_id or r["posting_id"] != original["id"] for r in rows)
            or payment._sum(ctx, (payment._amount(ctx,r.get("functional_debit", r["debit"]),positive=False) for r in rows))
               != payment._sum(ctx, (payment._amount(ctx,r.get("functional_credit", r["credit"]),positive=False) for r in rows))):
        raise _bad()
    dependencies.add(("posting",original["id"]))
    dependencies.update(("ledger_entry",r["id"]) for r in rows)
    return original,rows


def _history(ctx, item, supplier_id, dependencies, verified, allocation_ids, remaining):
    item_currency = item.get("currency", ctx.currency) or ctx.currency
    a = supplier_payment_allocation
    rows = payment._rows(ctx, select(a).where(a.c.company_id == ctx.company_id,
        a.c.payable_id == item["id"]).order_by(a.c.id), min(payment.MAX_HISTORY_PER_ITEM,remaining),
        "delivery allocation history")
    seen, live, live_functional = set(), [], []
    for row in rows:
        if (row["company_id"] != ctx.company_id or row["payable_id"] != item["id"]
                or row["currency"] != item_currency or row["payment_id"] in seen):
            raise _bad()
        seen.add(row["payment_id"])
        prior = _one(ctx,supplier_payment,row["payment_id"])
        _header(ctx,prior,supplier_id)
        if prior["posting_date"] < item["posting_date"]:
            raise _bad()
        members = payment._payment_membership(ctx,prior,supplier_id,dependencies,verified,allocation_ids)
        member = members.get(row["id"])
        if member is None or any(member[k] != row[k] for k in
                ("company_id","payment_id","payable_id","currency","amount")):
            raise _bad()
        if prior["status"] == "posted":
            live.append(payment._amount(ctx,row["amount"], currency=item_currency))
            live_functional.append(payment._amount(ctx,row.get("functional_amount", row["amount"]),
                                                   positive=True, currency=ctx.currency))
        dependencies.update({("supplier_payment",prior["id"]),("supplier_payment_allocation",row["id"])})
    return (payment._sum(ctx,live, item_currency), payment._sum(ctx,live_functional), len(rows), seen)


def plan_reversal(ctx: Ctx, request: ReverseSupplierPayment) -> ReversalPlan:
    key, when = payment._id(request.payment_id), payment._date(request.reversal_date)
    if request.reason is not None and (not isinstance(request.reason,str) or len(request.reason)>140):
        raise Refusal("A reversal reason is text of at most 140 characters.", "payment_reversal_reason")
    if when > ctx.today: raise Refusal("A reversal can't be dated in the future.", "future_date")
    pay = _one(ctx,supplier_payment,key)
    _header(ctx,pay)
    if pay["status"] == "reversed": raise Refusal(f"{pay['number']} is already reversed.", "already_reversed")
    if pay["reverse_operation_key"] is not None: raise _bad()
    if when < pay["posting_date"]: raise Refusal("A reversal cannot be dated before its payment.", "reversal_before_original")
    supplier = payment._supplier(ctx,pay["supplier_id"])
    pay_currency = pay.get("currency", ctx.currency) or ctx.currency
    home_payment = pay_currency == ctx.currency
    amount = payment._amount(ctx,pay["amount"], currency=pay_currency)
    functional_amount = payment._amount(ctx,pay.get("functional_amount", pay["amount"]), positive=True)
    dependencies = {("company",ctx.company_id),("party",supplier["id"]),("supplier_payment",key)}
    original,lines = _posting(ctx,PAYMENT,key,pay["posting_date"],dependencies)
    # Bound and certify the append-only original BEFORE shared check_reverse's .all().
    if home_payment:
        if len(lines)!=2: raise _bad("This payment does not have the supported original payable and bank posting.")
        debits = [r for r in lines if payment._amount(ctx,r["debit"],positive=False)>0]
        credits = [r for r in lines if payment._amount(ctx,r["credit"],positive=False)>0]
        if (len(debits)!=1 or len(credits)!=1 or debits[0] is credits[0]
                or debits[0]["party_id"] != supplier["id"] or credits[0]["party_id"] is not None
                or payment._amount(ctx,debits[0]["debit"])!=amount
                or payment._amount(ctx,credits[0]["credit"])!=amount
                or payment._amount(ctx,debits[0]["credit"],positive=False)!=0
                or payment._amount(ctx,credits[0]["debit"],positive=False)!=0
                or credits[0]["account_id"] != pay["account_id"]):
            raise _bad()
        ap_id = debits[0]["account_id"]
        accounts = {i:_one(ctx,m.account,i) for i in {ap_id,pay["account_id"]}}
        if ap_id == pay["account_id"]: raise _bad()
    else:
        if len(lines) < 2 or len(lines) % 2 != 0:
            raise _bad("This payment does not have the supported original payable and bank posting.")
        main_debits = [r for r in lines if r.get("currency", ctx.currency) == pay_currency
                       and payment._amount(ctx,r["debit"], currency=pay_currency, positive=False) > 0]
        bank_credits = [r for r in lines if r["account_id"] == pay["account_id"]
                        and r.get("currency", ctx.currency) == ctx.currency
                        and payment._amount(ctx,r["credit"],positive=False) > 0
                        and r["party_id"] is None]
        if (len(main_debits) != 1 or len(bank_credits) != 1
                or main_debits[0]["party_id"] != supplier["id"]
                or payment._amount(ctx,main_debits[0]["debit"], currency=pay_currency) != amount
                or payment._amount(ctx,main_debits[0].get("functional_debit"),positive=False) != functional_amount
                or payment._amount(ctx,bank_credits[0]["credit"]) != functional_amount):
            raise _bad()
        ap_id = main_debits[0]["account_id"]
        account_ids = {ap_id, pay["account_id"]}
        for r in lines:
            if r.get("currency", ctx.currency) == ctx.currency and r["account_id"] not in account_ids:
                account_ids.add(r["account_id"])
        accounts = {i:_one(ctx,m.account,i) for i in account_ids}
        if ap_id == pay["account_id"]: raise _bad()
    dependencies.update(("account",i) for i in accounts)
    mirror = tuple(ledger.check_reverse(ctx,original["id"],when))
    reversal_period = dict(ledger.open_period(ctx,when))
    # The original period may be closed; do not ask open_period to reopen/refuse it.
    periods = payment._rows(ctx,select(m.fiscal_period).where(m.fiscal_period.c.company_id==ctx.company_id,
        m.fiscal_period.c.start_date<=pay["posting_date"],m.fiscal_period.c.end_date>=pay["posting_date"]),
        1,"original fiscal periods")
    if len(periods)!=1: raise _bad("The payment's original fiscal period is missing.")
    original_period=periods[0]
    for period in (original_period,reversal_period):
        dependencies.update({("fiscal_period",period["id"]),("fiscal_year",period["fiscal_year_id"])})
    verified,allocation_ids = {},set()
    # older books may hold a payment that reached fewer bills than its amount: it reverses whole all the same
    members=payment._payment_membership(ctx,pay,supplier["id"],dependencies,verified,allocation_ids,short=True)
    releases=[];history_count=0
    for allocation in sorted(members.values(),key=lambda r:r["payable_id"]):
        item=_one(ctx,supplier_payable,allocation["payable_id"])
        item_currency = item.get("currency", ctx.currency) or ctx.currency
        value=payment._amount(ctx,allocation["amount"], currency=item_currency)
        blocal=payment._amount(ctx,allocation.get("functional_amount", allocation["amount"]), positive=True)
        before=payment._amount(ctx,item["outstanding"],positive=False, currency=item_currency)
        functional_before=payment._amount(ctx,item.get("functional_outstanding", item["outstanding"]),positive=False)
        total=payment._amount(ctx,item["amount"], currency=item_currency)
        functional_total=payment._amount(ctx,item.get("functional_amount", item["amount"]), positive=True)
        if (item["status"] not in ("open","paid") or (item["status"]=="paid") != (before==0)
                or before>total or functional_before>functional_total): raise _bad()
        opening = item["source_type"] == payment.payables.OPENING
        kind = payment.payables.OPENING if opening else item["source_type"]
        voucher = item["source_voucher_id"] if opening else item["source_id"]
        source,source_lines=_posting(ctx,kind,voucher,item["posting_date"],dependencies)
        if opening and (source["id"] != item["posting_id"] or source["memo"] != item["source_number"]):
            raise _bad()
        if ctx.conn.execute(select(m.posting.c.id).where(m.posting.c.company_id==ctx.company_id,
                m.posting.c.reverses_posting_id==source["id"]).limit(1)).first():
            raise _bad("A delivery settled by this payment has been reversed.")
        party_lines=[r for r in source_lines if r["party_id"] is not None]
        if opening:
            party_lines=[r for r in party_lines if r["party_id"] == supplier["id"]]
        if (len(party_lines)!=1 or party_lines[0]["account_id"]!=ap_id
                or (opening and party_lines[0]["line_no"] != item["control_line_no"])
                or party_lines[0]["party_id"]!=supplier["id"]): raise _bad()
        if item_currency == ctx.currency:
            if (payment._amount(ctx,party_lines[0]["credit"])!=total
                    or payment._amount(ctx,party_lines[0]["debit"],positive=False)!=0): raise _bad()
        else:
            if (payment._amount(ctx,party_lines[0]["credit"], currency=item_currency)!=total
                    or payment._amount(ctx,party_lines[0].get("functional_credit"),positive=False)!=functional_total):
                raise _bad()
        live,live_functional,count,payments_seen=_history(ctx,item,supplier["id"],dependencies,verified,allocation_ids,
                                         payment.MAX_HISTORY-history_count)
        history_count+=count
        # What supplier credits took off the item counts as the payment check counts it.
        credit,functional_credit=payment.payables.credited(ctx,item["id"],item_currency)
        if (pay["id"] not in payments_seen or total-live-credit!=before
                or functional_total-live_functional-functional_credit!=functional_before):
            raise _bad()
        after=payment._sum(ctx,(before,value), item_currency)
        functional_after=payment._sum(ctx,(functional_before,blocal))
        if after>total or functional_after>functional_total: raise _bad()
        releases.append(Release(allocation,item,value,before,after,blocal,functional_before,functional_after))
    mode,external=integration.system_of_record(ctx,"accounting")
    codes={}
    if mode=="external":
        codes=integration.account_codes(ctx,external,list(accounts))
        mappings=payment._rows(ctx,select(m.account_map).where(m.account_map.c.company_id==ctx.company_id,
            m.account_map.c.external_system==external,m.account_map.c.account_id.in_(accounts)),len(accounts),"account mappings")
        dependencies.update(("account_map",row["id"]) for row in mappings)
    rate_spelling = format(to_decimal(pay["rate"]), "f") if pay.get("rate") is not None else None
    return ReversalPlan(request,pay,supplier,original,mirror,tuple(releases),amount,accounts,
        original_period,reversal_period,tuple(sorted(dependencies)),mode,external,codes,
        pay_currency, rate_spelling, None, False, functional_amount)


def _preview_plan(ctx: Ctx,plan: ReversalPlan) -> Preview:
    sh=Shown(ctx.currency);sh.title("Reverse a supplier payment")
    sh.line("Payment",plan.payment["number"]);sh.line("Supplier",plan.supplier["name"])
    home = (plan.currency or ctx.currency) == ctx.currency
    if not home:
        sh.line("Currency", plan.currency)
        if plan.rate_spelling is not None:
            sh.line("Rate", f"1 {plan.currency} = {plan.rate_spelling} {ctx.currency}")
    sh.line("Original date",plan.payment["posting_date"].isoformat())
    sh.line("Reversal date",plan.request.reversal_date.isoformat())
    if home:
        sh.line("Amount paid",sh.amount(plan.amount))
    else:
        foreign_text = fmt(plan.amount, plan.currency)
        functional_text = sh.amount(plan.functional_amount or Decimal(0))
        sh.line("Amount paid", f"{foreign_text} {plan.currency} = {functional_text} {ctx.currency}")
    if plan.request.reason: sh.line("Reason",plan.request.reason)
    pay_currency = plan.currency or ctx.currency
    left = plan.amount - sum((release.amount for release in plan.releases), Decimal(0))
    if left:
        part = sh.amount(left) if home else f"{fmt(left, pay_currency)} {pay_currency}"
        sh.line("Reached no bill", f"{part} of the payment reached no bill; it goes back to the bank account "
                "with the rest.")
    for release in plan.releases:
        if home:
            sh.line(release.item["source_number"],f"{sh.amount(release.amount)} owed again: outstanding "
                f"{sh.amount(release.before)} to {sh.amount(release.after)}; {release.item['status']} to open.")
        else:
            item_currency = release.item.get("currency", plan.currency) or plan.currency
            applied_foreign = fmt(release.amount, item_currency)
            before_foreign = fmt(release.before, item_currency)
            after_foreign = fmt(release.after, item_currency)
            applied_functional = sh.amount(release.functional_amount or Decimal(0))
            before_functional = sh.amount(release.functional_before or Decimal(0))
            after_functional = sh.amount(release.functional_after or Decimal(0))
            sh.line(release.item["source_number"],
                    f"{applied_foreign} {item_currency} = {applied_functional} {ctx.currency} owed again: outstanding "
                    f"{before_foreign} {item_currency} = {before_functional} {ctx.currency} to "
                    f"{after_foreign} {item_currency} = {after_functional} {ctx.currency}; "
                    f"{release.item['status']} to open.")
    sh.line("Accounting destination","ERPClaw general ledger" if plan.mode=="native" else
            f"{plan.external}: ERPClaw sub-ledger, with the journal staged for this system")
    for line in plan.mirror:
        account=plan.accounts[line.account_id]
        mapped=f" (external account {plan.codes[line.account_id]})" if plan.mode=="external" else ""
        side,value=("debit",line.debit) if line.debit else ("credit",line.credit)
        party=f" ({plan.supplier['name']})" if line.party_id else ""
        line_currency = line.currency or ctx.currency
        if line_currency == ctx.currency:
            sh.book(f"{account['number']} {account['name']}{party}{mapped}: {side} {sh.amount(value)} {ctx.currency}")
        else:
            functional_value = line.functional_debit or line.functional_credit or Decimal(0)
            foreign_text = fmt(value, line_currency)
            functional_text = sh.amount(functional_value)
            sh.book(f"{account['number']} {account['name']}{party}{mapped}: {side} "
                    f"{foreign_text} {line_currency} = {functional_text} {ctx.currency}")
    sh.line("Original entries",f"The original entries stay; reversing entries are added on {plan.request.reversal_date.isoformat()}.")
    if plan.original_period["id"]!=plan.reversal_period["id"]:
        sh.warning(f"{plan.payment['number']} stays in the period beginning {plan.original_period['start_date']}; "
                   f"this reversal is in the period beginning {plan.reversal_period['start_date']}.")
    sh.warning("Use this when the payment was not made or was recorded by mistake: it puts the money back in "
               "the bank account in the books, and the supplier is owed it again.")
    for entry in getattr(plan.request, "filled", ()):
        sh.filled(entry["field"], entry["value"], entry["why"], entry["text"])
    # the approval amount: what the reversal reopens, in the books currency
    reopened=sum((release.functional_amount for release in plan.releases),Decimal(0))
    if left:  # a payment that reached fewer bills than its amount is approved for all of it
        reopened=max(reopened,plan.functional_amount or Decimal(0))
    return Preview(sh.card(),"supplier-payment-reversal-v1",needs=ApprovalNeeds(amount=reopened))


def preview_reversal(ctx,request): return _preview_plan(ctx,plan_reversal(ctx,request))


def reversal_read_set(ctx,request): return list(plan_reversal(ctx,request).read_set)


def _approval(ctx,key):
    from .plugins import REGISTRY
    approval_id=approvals.committing(ctx)
    contract=REGISTRY.contracts.get(NAME);owner=REGISTRY.plugins.get("core")
    if (approval_id is None or contract is None or owner is None or REGISTRY.contract_plugin.get(NAME)!="core"
            or contract.name!=NAME or contract.plugin!="core" or contract.effect!="write" or contract.planned is not None
            or owner.manifest.contracts.get(NAME)!="write" or PAYMENT not in owner.manifest.voucher_types):
        raise Refusal("A supplier payment reverses only in its registered Core card's active approved commit.","not_approved")
    row=ctx.conn.execute(select(m.approval).where(m.approval.c.id==approval_id,
        m.approval.c.company_id==ctx.company_id)).mappings().first()
    if (row is None or row["id"]!=approval_id or row["company_id"]!=ctx.company_id
            or row["contract"]!=NAME or row["status"]!="consumed" or not isinstance(key,str) or not key
            or row["operation_key"]!=key):
        raise Refusal("The active reversal approval does not name this company and operation.","not_approved")
    if ctx.conn.execute(select(m.operation_outcome.c.key).where(m.operation_outcome.c.approval_id==approval_id)).first():
        raise Refusal("This reversal approval already has an outcome.","not_approved")
    if ctx.conn.execute(select(supplier_payment.c.id).where(supplier_payment.c.reverse_operation_key==key)).first():
        raise Refusal("This reversal operation is already stored; read its outcome instead.","already_reversed")
    return dict(row),contract


def _approved_plan(ctx,request,key):
    from .plugins import REGISTRY
    card,contract=_approval(ctx,key)
    plan=plan_reversal(ctx,request)
    try:
        stored=json.loads(card["card_json"]);rows=json.loads(card["read_set_json"]);args=json.loads(card["args_json"])
        renderer=replace(contract,preview=lambda context,unused:_preview_plan(context,plan))
        actual=approvals._preview(ctx,renderer,request,stored.get("date_source"))
        try:
            from . import repeat_note as _repeat_note
            _kept=[w for w in stored.get("warnings",[]) if _repeat_note.is_repeat_note(w)]
            if _kept: actual={**actual,"warnings":[*actual.get("warnings",[]),*_kept]}
        except Exception as exc:
            import logging
            logging.getLogger(__name__).warning(
                "reverse_supplier_payment_recheck_note_failed: %s: %s", type(exc).__name__, exc)
        actual_rows=[[t,k,approvals._row_digest(ctx.conn,t,k)] for t,k in plan.read_set]
        current={**card,"contract_version":REGISTRY.plugins["core"].version,"impl_version":approvals.impl_version(contract)}
        match=(actual==stored and actual_rows==rows
               and hmac.compare_digest(approvals.digest(approvals._fields(current,args,actual_rows,actual)),card["digest"]))
    except (ValueError,TypeError,KeyError,AttributeError):
        raise Refusal("The reversal approval is incomplete; request a fresh card.","stale") from None
    if not match: raise Refusal("The payment, its source rows or accounting destination changed; request a fresh card.","stale")
    final,_=_approval(ctx,key)
    if final!=card: raise Refusal("The reversal approval changed before its effect.","stale")
    return plan


def commit_reversal(ctx: Ctx,request: ReverseSupplierPayment,operation_key: str) -> Result:
    plan=_approved_plan(ctx,request,operation_key)
    # Core owns the chain/read-set locks and savepoint. Every failure propagates.
    reversed_posting=ledger.reverse(ctx,plan.original["id"],request.reversal_date)
    pay=plan.payment
    pay_currency = pay.get("currency", ctx.currency) or ctx.currency
    home = pay_currency == ctx.currency
    changed=ctx.conn.execute(supplier_payment.update().where(supplier_payment.c.company_id==ctx.company_id,
        supplier_payment.c.id==pay["id"],supplier_payment.c.status=="posted",
        supplier_payment.c.reverse_operation_key.is_(None),supplier_payment.c.operation_key==pay["operation_key"],
        supplier_payment.c.supplier_id==pay["supplier_id"],supplier_payment.c.currency==pay_currency,
        supplier_payment.c.amount==pay["amount"],supplier_payment.c.account_id==pay["account_id"])
        .values(status="reversed",reverse_operation_key=operation_key))
    if changed.rowcount!=1: raise Refusal("The payment changed during its reversal; nothing was saved.","conflict")
    for release in plan.releases:
        item=release.item
        item_currency = item.get("currency", ctx.currency) or ctx.currency
        blocal = release.functional_amount if release.functional_amount is not None else release.amount
        functional_before = release.functional_before if release.functional_before is not None else release.before
        functional_after = release.functional_after if release.functional_after is not None else release.after
        where = [supplier_payable.c.company_id==ctx.company_id,
            supplier_payable.c.id==item["id"],supplier_payable.c.supplier_id==pay["supplier_id"],
            supplier_payable.c.currency==item_currency,supplier_payable.c.source_type==item["source_type"],
            supplier_payable.c.source_id==item["source_id"],supplier_payable.c.amount==item["amount"],
            supplier_payable.c.status==item["status"],supplier_payable.c.outstanding==release.before]
        if release.functional_before is not None:
            where.append(supplier_payable.c.functional_outstanding==functional_before)
        changed=ctx.conn.execute(supplier_payable.update().where(*where)
            .values(outstanding=release.after,functional_outstanding=functional_after,status="open"))
        if changed.rowcount!=1: raise Refusal("A delivery changed during the reversal; nothing was saved.","conflict")
    # The reversed voucher leaves every bank line link: its lines can be matched again. A host without the bank
    # plugin skips this (no bank code, no bank links); books with the bank plugin off refuse plugin_not_enabled.
    # Deletes happen only inside an approved reversal: a direct call outside a commit unlinks nothing.
    from .plugins import REGISTRY,call_service
    if "bank" in REGISTRY.plugins and approvals.committing(ctx) is not None:
        try:
            call_service(ctx,"core","bank.unlink_voucher",{
                "voucher_type":PAYMENT,"voucher_id":pay["id"],"number":pay["number"]})
        except Refusal as exc:
            if exc.code!="plugin_not_enabled":
                raise
    audit(ctx,NAME,PAYMENT,pay["id"],detail={"number":pay["number"],"reason":request.reason or "",
        "posting_id":reversed_posting.posting_id,"operation_key":operation_key})
    sh=Shown(ctx.currency)
    if home:
        amount=sh.amount(plan.amount,"amount",pay["number"])
        parts,figures=[],[amount]
        for release in plan.releases:
            reopened=sh.amount(release.amount,"reopened",release.item["source_number"])
            figures.append(reopened)
            parts.append(f"{release.item['source_number']} is owed {reopened} again")
        return Result(f"Reversed {pay['number']} ({amount} {ctx.currency}) on {request.reversal_date.isoformat()}"
            + "".join((": ", "; ".join(parts)) if parts else ())+". The original entries are kept.",
            {"id":pay["id"],"number":pay["number"],"posting_id":reversed_posting.posting_id},
            figures,sh.amounts)
    foreign_text = fmt(plan.amount, pay_currency)
    functional_text = sh.amount(plan.functional_amount or Decimal(0),"amount",pay["number"])
    paid_text = f"{foreign_text} {pay_currency} = {functional_text} {ctx.currency}"
    parts,figures=[],[paid_text]
    for release in plan.releases:
        item_currency = release.item.get("currency", pay_currency) or pay_currency
        reopened_foreign = fmt(release.amount, item_currency)
        reopened_functional = sh.amount(release.functional_amount or Decimal(0),"reopened",release.item["source_number"])
        reopened = f"{reopened_foreign} {item_currency} = {reopened_functional} {ctx.currency}"
        figures.append(reopened)
        parts.append(f"{release.item['source_number']} is owed {reopened} again")
    return Result(f"Reversed {pay['number']} ({paid_text}) on {request.reversal_date.isoformat()}"
        + "".join((": ", "; ".join(parts)) if parts else ())+". The original entries are kept.",
        {"id":pay["id"],"number":pay["number"],"posting_id":reversed_posting.posting_id},
        figures,sh.amounts)


def find_reversal_by_key(ctx: Ctx,key: str) -> Result | None:
    outcome,approval=m.operation_outcome,m.approval
    raw=ctx.conn.execute(select(outcome.c.result_json).join(approval,approval.c.id==outcome.c.approval_id).where(
        outcome.c.company_id==ctx.company_id,approval.c.company_id==ctx.company_id,
        outcome.c.key==key,outcome.c.status=="committed",approval.c.contract==NAME)).scalar_one_or_none()
    if raw is None: return None
    stored=json.loads(raw)
    # The operation key is a card value: an outcome stored before it left the result keeps it out on a replay.
    data={k:v for k,v in stored.get("data",{}).items() if k!="operation_key"}
    return Result(stored["text"],data,stored.get("figures",[]),
                  [Amount(**amount) for amount in stored.get("amounts",[])])

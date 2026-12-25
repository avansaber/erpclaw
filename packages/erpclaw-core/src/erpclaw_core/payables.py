"""Payable items, behind engine-owned approved commits.

This internal slice opens and closes delivery items and supplies the ledger's
role-based source refusal. It registers no supplier, payment or owed-read contract,
resolves no owner/model name or identity. Callers hold the
company chain and (for delivery reversal) stock heads before this item's row, and
own the transaction, posting and approved read-set/recompute checks. The ledger's database source guard remains a separate backstop.
What a plugin's credits took off an item comes from that plugin's own `payable_credits` read (`credited`).
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select, text

from . import dialect, ledger, models as m
from .common import Ctx, Refusal, audit, new_id, now
from .db import Runtime
from .money import MoneyError, fmt, quantize, to_amount, to_decimal
from .payable_tables import supplier_payable

DELIVERY = "stock_goods_received"
PAYMENT = "supplier_payment"
REVERSAL = ":reversal"
OPENING = "opening"
BILL = "supplier_bill"
# The name of the read service a plugin offers when its credits lower payable items: it takes one item's
# `payable_id` and answers what its credits took off that item, `amount` and `functional_amount`.
CREDITS_READ = "payable_credits"
# The same figures for all of one supplier's open items in one read: it takes `supplier_id` and answers, for each
# open item its credits took from, `payable_id`, `amount` and `functional_amount`.
CREDITS_BY_SUPPLIER = "supplier_payable_credits"
SOURCE_TEXT = ("Only an approved opening position, a delivery still owed or a supplier payment can change what a supplier "
               "is owed in these books. For a wrong supplier amount, pay or reverse against the actual items, or ask "
               "your accountant; do not journal the payable account.")

# The hold's two columns join the runtime policy here, beside the writer that sets them: a held bill's posting
# stays, only payment waits, so the hold and its release date move without any other column changing.
_payable_policy = supplier_payable.info["runtime"]
if "on_hold" not in _payable_policy.update or "hold_until" not in _payable_policy.update:
    supplier_payable.info["runtime"] = Runtime(
        insert=_payable_policy.insert,
        update=tuple(dict.fromkeys((*_payable_policy.update, "on_hold", "hold_until"))),
        delete=_payable_policy.delete, lock=_payable_policy.lock)


def payable_sources() -> tuple[str, ...]:
    """The voucher types the loaded plugins declare as payable sources, in registry order."""
    from .plugins import owed_sources

    return tuple(decl.voucher_type for _, decl in owed_sources("payable"))


def item_sources() -> tuple[str, ...]:
    """The payable sources that open a supplier's item, in registry order."""
    from .plugins import owed_sources

    return tuple(decl.voucher_type for _, decl in owed_sources("payable") if decl.item)


def writers() -> tuple[str, ...]:
    """The plugins that declare an item source: the ones whose approved commits open and close items."""
    from .plugins import owed_sources

    return tuple(dict.fromkeys(owner for owner, decl in owed_sources("payable") if decl.item))


def credited(ctx: Ctx, payable_id: str, currency: str) -> tuple[Decimal, Decimal]:
    """What supplier credits took off one payable item, as (its amount in the item's `currency`, its amount in the
    books currency): the sum of the `payable_credits` read service of each plugin that declares a payable source
    and whose tables are in these books, on or off. Core reads no plugin's table; the plugin's service does.
    (0, 0) when no plugin offers one. An answer that is not an amount of at least zero is refused."""
    amount, functional = Decimal(0), Decimal(0)
    for owner, service in _credit_readers(ctx):
        out = _ask_credits(ctx, owner, service, {"payable_id": payable_id})
        took, took_functional = _credit_amounts(ctx, out, currency)
        amount += took
        functional += took_functional
    return quantize(amount, currency), quantize(functional, ctx.currency)


def credited_items(ctx: Ctx, supplier_id: str, currencies: dict[str, str]) -> dict[str, tuple[Decimal, Decimal]]:
    """What `credited` gives, for each of one supplier's open items (`currencies`: item id to its currency). A
    plugin that offers the by-supplier read is asked once; one that offers only the one-item read, once an item."""
    from .plugins import REGISTRY

    totals = {key: (Decimal(0), Decimal(0)) for key in currencies}

    def add(key: str, out) -> None:
        took, took_functional = _credit_amounts(ctx, out, currencies[key])
        totals[key] = (totals[key][0] + took, totals[key][1] + took_functional)

    for owner, service in _credit_readers(ctx):
        by_supplier = REGISTRY.services.get(f"{owner}.{CREDITS_BY_SUPPLIER}")
        if by_supplier is not None and by_supplier.effect == "read":
            for row in _ask_credits(ctx, owner, by_supplier, {"supplier_id": supplier_id}).items:
                if row.payable_id in totals:
                    add(row.payable_id, row)
        else:
            for key in currencies:
                add(key, _ask_credits(ctx, owner, service, {"payable_id": key}))
    return {key: (quantize(took, currencies[key]), quantize(functional, ctx.currency))
            for key, (took, functional) in totals.items()}


def _credit_readers(ctx: Ctx):
    """Each plugin that declares a payable source, offers the payable credits read and has its tables in these
    books, with that service."""
    from .plugins import REGISTRY, owed_sources

    for owner in dict.fromkeys(owner for owner, _ in owed_sources("payable")):
        service = REGISTRY.services.get(f"{owner}.{CREDITS_READ}")
        if service is None or service.effect != "read":
            continue
        if ctx.conn.execute(select(m.plugin_install.c.name).where(m.plugin_install.c.name == owner)).first() is None:
            continue
        yield owner, service


def _ask_credits(ctx: Ctx, owner: str, service, asked: dict):
    from . import approval_scope, outside_runs

    inp = service.input_model.model_validate(asked)
    with approval_scope._service(ctx, "core", owner, "read"), outside_runs.closed():
        return service.output_model.model_validate(service.fn(ctx, inp))


def _credit_amounts(ctx: Ctx, out, currency: str) -> tuple[Decimal, Decimal]:
    try:
        took, took_functional = to_amount(out.amount, currency), to_amount(out.functional_amount, ctx.currency)
    except MoneyError:
        raise Refusal("A supplier credit's stored amount is not an amount.", "payment_source") from None
    if took < 0 or took_functional < 0:
        raise Refusal("A supplier credit's stored amount is below zero.", "payment_source")
    return took, took_functional


def check_payable_source(ctx: Ctx, voucher_type: str, lines: list, *, preview: bool = False) -> None:
    """The payable-source rule, by role: a line naming a party on an account of role `payable` is refused unless the
    voucher type is a payable source. The posting service calls it on its cleaned lines, before any write."""
    if voucher_type != OPENING and voucher_type in payable_sources():
        return
    if voucher_type == OPENING and (preview or _opening_approved(ctx)):
        return
    ids = {ln.account_id for ln in lines if ln.party_id is not None}
    if not ids:
        return
    if ctx.conn.execute(select(m.account.c.id).where(m.account.c.company_id == ctx.company_id, m.account.c.id.in_(ids),
                                       m.account.c.account_type == "payable")
                        .limit(1)).first():
        raise Refusal(SOURCE_TEXT, "payable_source_not_allowed")

def _opening_approved(ctx: Ctx) -> bool:
    from .approvals import committing

    approval_id = committing(ctx)
    if not approval_id:
        return False
    return ctx.conn.execute(select(m.approval.c.id).where(
        m.approval.c.id == approval_id, m.approval.c.company_id == ctx.company_id,
        m.approval.c.contract == "record_opening_position", m.approval.c.status == "consumed"
    )).first() is not None


def _authorize(ctx: Ctx) -> None:
    """Require this company's in-flight approval, not a completed outcome, whose card's plugin is a writer, or
    whose plugin acting now is one: a card of another plugin that calls a writer's service opens that writer's
    items, and a plugin that is no writer is refused when it calls here itself.

    Core has already locked the company chain before calling its contract commit.
    The supplied context is engine-owned; this helper is no independent request or
    supplier-identity authority, and offers no internal bypass.
    """
    from .approval_scope import _caller_owner
    from .makers import card_plugin

    plugin = card_plugin(ctx)
    allowed = writers()
    if plugin is None or (plugin not in allowed and _caller_owner(ctx) not in allowed):
        raise Refusal("What a supplier is owed changes only inside the commit of an approved card that may change it.",
                      "not_approved")

def payable_account(ctx: Ctx) -> dict:
    return ledger.account_by_type(ctx, "payable")

def paying_account(ctx: Ctx, said: str | None, field: str = "pay_from", *, use_default: bool = False) -> dict:
    """Resolve the bank or cash account to pay from: the default when none is named and one is marked (only when
    the caller opts in with `use_default`), else the only bank one; the named one when one is named, by whole
    name, number or "number name" first, then by the said words, each a word of the name letter for letter, then
    by the rule that drops each said word that comes near no word of any name and holds the words left letter for
    letter. A word that is only like a name ("Amex" beside Apex Bank) is a question. A word fit carries
    `Read_as`, the sentence the card shows."""
    from .masters import _core_list, _fits, _holds, _norm, _word_match

    bank_rows = [dict(row) for row in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.account_type == "bank",
        m.account.c.is_group.is_(False)).order_by(m.account.c.number)).mappings()]
    bank_live = [row for row in bank_rows if not row["frozen"]]
    bank_labels = [f"{row['number']} {row['name']}" for row in bank_live]
    bank_choices = [{"label": label, "ref": label} for label in bank_labels]
    if not said:
        if use_default:
            from .bank_default import default_bank_account

            default = default_bank_account(ctx, "core")
            if default is not None:
                hit = next((row for row in bank_live if row["id"] == default["id"]), None)
                if hit is not None:
                    return {**hit, "Detail": default["Detail"]}
        if len(bank_live) == 1:
            return bank_live[0]
        if not bank_live:
            raise Refusal("Which account should the money come from? There are no bank accounts.",
                          "account_missing", field=field)
        raise Refusal(f"Which account should the money come from? {', '.join(bank_labels)}", "account_ambiguous",
                      options=bank_labels, field=field, choices=bank_choices)
    rows = [dict(row) for row in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.account_type.in_(["bank", "cash"]),
        m.account.c.is_group.is_(False)).order_by(m.account.c.number)).mappings()]
    live = [row for row in rows if not row["frozen"]]
    labels = [f"{row['number']} {row['name']}" for row in live]
    choices = [{"label": label, "ref": label} for label in labels]

    def _frozen(row: dict) -> Refusal:
        return Refusal(f"{row['number']} {row['name']} is frozen.", "account_frozen")

    def _ambiguous(fits: list[dict]) -> Refusal:
        fit = [f"{row['number']} {row['name']}" for row in fits if not row["frozen"]]
        if not fit:
            return _frozen(fits[0])
        return Refusal(f"Which account did you mean by '{said}'? {', '.join(fit)}", "account_ambiguous",
                       options=fit, field=field,
                       choices=[{"label": label, "ref": label} for label in fit])

    def _read(row: dict) -> dict:
        return {**row, "Read_as": f"'{said}' was read as {row['number']} {row['name']}."}

    matched = [row for row in rows if _norm(said) in {
        _norm(row["name"]), _norm(row["number"]), _norm(f"{row['number']} {row['name']}")}]
    if len(matched) == 1:
        if matched[0]["frozen"]:
            raise _frozen(matched[0])
        return matched[0]
    # No row is named by its whole name or number: each sent word must be a word of one name, letter for letter
    # (an accent may be left out). Words that come near no word of any name are dropped first ("my savings").
    # A word that comes near a name without being it ("Amex" beside Apex Bank) is a question, never a landing.
    fits = [row for row in rows if _holds(said, row["name"], False)]
    if len(fits) == 1:
        if fits[0]["frozen"]:
            raise _frozen(fits[0])
        return _read(fits[0])
    if len(fits) > 1:
        raise _ambiguous(fits)
    want = _core_list(said)
    names = {row["id"]: _core_list(row["name"]) for row in rows}
    near = [row for row in rows if _fits(want, names[row["id"]], False)]
    if near:
        raise _ambiguous(near)
    kept = [w for w in want if any(
        any(_word_match(w, h, False) for h in names[row["id"]]) or w == _norm(row["number"]) for row in rows)]
    if kept:
        again = [row for row in rows if _holds(" ".join(kept), row["name"], False)]
        if len(again) == 1:
            if again[0]["frozen"]:
                raise _frozen(again[0])
            return _read(again[0])
        close = again or [row for row in rows if _fits(kept, names[row["id"]], False)]
        if close:
            raise _ambiguous(close)
    raise Refusal(f"Which account did you mean by '{said}'? {', '.join(labels)}", "account_unknown",
                  options=labels, field=field, choices=choices)


def _amount(ctx: Ctx, value, what: str) -> Decimal:
    try:
        amount = to_amount(value, ctx.currency)
    except MoneyError as e:
        raise Refusal(f"{what} must be a plain amount in {ctx.currency}: {e}.", "bad_amount") from None
    if amount <= 0:
        raise Refusal(f"{what} must be more than zero.", "bad_amount")
    return amount

def _supplier(ctx: Ctx, supplier_id: str) -> dict:
    row = ctx.conn.execute(select(m.party).where(m.party.c.company_id == ctx.company_id,
                                                 m.party.c.id == supplier_id)).mappings().first()
    if row is None or row["kind"] != "supplier":
        raise Refusal("A payable must name a supplier of this company.", "bad_party")
    return dict(row)

def open_item(ctx: Ctx, *, supplier_id: str, source_type: str, source_id: str, source_number: str,
              posting_date: date, amount, posting_id: str | None = None, control_line_no: int | None = None,
              source_voucher_id: str | None = None, opening_sequence: int | None = None,
              old_reference: str | None = None, due_date: date | None = None,
              currency: str | None = None, rate=None,
              functional_currency: str | None = None, functional_amount=None,
              functional_outstanding=None) -> ledger.Line:
    """Open the supplier payable item for one still-owed posting, in the caller's transaction, and return its line
    (Accounts Payable credit, the supplier as party) for that posting. Refused outside an approved commit of core,
    the stock plugin or the purchases plugin. The caller owns the transaction and its posting."""
    if source_type == OPENING:
        from .opening_position import _opening_item_commit

        if _opening_item_commit.get() is not ctx or not _opening_approved(ctx):
            raise Refusal(SOURCE_TEXT, "payable_source_not_allowed")
    _authorize(ctx)
    if source_type not in item_sources():
        raise Refusal(SOURCE_TEXT, "payable_source_not_allowed")
    bill_currency = currency or ctx.currency
    try:
        value = to_amount(amount, bill_currency)
    except MoneyError as e:
        raise Refusal(f"A payable must be a plain amount in {bill_currency}: {e}.", "bad_amount") from None
    if value <= 0:
        raise Refusal("A payable must be more than zero.", "bad_amount")
    _supplier(ctx, supplier_id)
    ap = payable_account(ctx)
    home = bill_currency == ctx.currency
    if home:
        rate_value = None
        functional_code = ctx.currency
        functional_value = value
        functional_due = value
    else:
        if functional_currency is None or functional_amount is None or functional_outstanding is None:
            raise Refusal("A foreign payable needs its books amounts.", "payment_source")
        try:
            functional_value = to_amount(functional_amount, ctx.currency)
            functional_due = to_amount(functional_outstanding, ctx.currency)
        except MoneyError as e:
            raise Refusal(f"A payable must be a plain amount in {ctx.currency}: {e}.", "bad_amount") from None
        functional_code = functional_currency
        if functional_code != ctx.currency:
            raise Refusal("A payable's books currency must be the books currency.", "payment_source")
        if rate is None:
            raise Refusal("A foreign payable needs its rate.", "payment_source")
        rate_value = to_decimal(rate) if not isinstance(rate, Decimal) else rate
    linkage = {}
    if source_type == OPENING:
        if not posting_id or not source_voucher_id or not control_line_no or not opening_sequence:
            raise Refusal("A supplier starting figure needs its actual posting and payable line.", "payment_source")
        linkage = dict(posting_id=posting_id, control_line_no=control_line_no,
            source_voucher_id=source_voucher_id, opening_sequence=opening_sequence,
            old_reference=old_reference, due_date=due_date)
        from .supplier_payments import _source, MAX_HISTORY

        _source(ctx, dict(id=source_id, company_id=ctx.company_id, supplier_id=supplier_id,
            source_type=source_type, source_id=source_id, source_number=source_number, posting_date=posting_date,
            currency=ctx.currency, amount=value, outstanding=value, status="open",
            rate=None, functional_currency=ctx.currency, functional_amount=value,
            functional_outstanding=value, **linkage),
            supplier_id, ap, set(), MAX_HISTORY, {}, set())
    elif source_type == BILL:
        linkage = dict(due_date=due_date)
        if old_reference is not None:  # a bill brought in from earlier books keeps its old number
            linkage["old_reference"] = old_reference
    ctx.conn.execute(supplier_payable.insert().values(
        id=new_id(), company_id=ctx.company_id, supplier_id=supplier_id, source_type=source_type, source_id=source_id,
        source_number=source_number, posting_date=posting_date, currency=bill_currency, amount=value,
        outstanding=value, status="open", created_at=now(),
        rate=rate_value, functional_currency=functional_code, functional_amount=functional_value,
        functional_outstanding=functional_due, **linkage))
    if home:
        return ledger.Line(ap["id"], credit=value, party_id=supplier_id)
    return ledger.Line(ap["id"], credit=value, party_id=supplier_id, currency=bill_currency,
                       rate=rate_value, functional_debit=quantize(Decimal(0), ctx.currency),
                       functional_credit=functional_value)

def _items(ctx: Ctx, supplier_id: str, *, status: tuple[str, ...] = ("open",)) -> list[dict]:
    """A supplier's items with one of `status` (all three: every item), oldest first: by date, then number. A read;
    a card's commit locks the ones it settles through its read set."""
    t = supplier_payable
    return [dict(r) for r in ctx.conn.execute(select(t).where(
        t.c.company_id == ctx.company_id, t.c.supplier_id == supplier_id, t.c.status.in_(status)).order_by(
        t.c.posting_date, t.c.source_number, t.c.opening_sequence, t.c.id)).mappings()]

def _item_by_source(ctx: Ctx, source_type: str, source_id: str, lock: bool = False) -> dict:
    if source_type not in (DELIVERY, BILL):
        raise Refusal(SOURCE_TEXT, "payable_source_not_allowed")
    t = supplier_payable
    q = select(t).where(t.c.company_id == ctx.company_id, t.c.source_type == source_type, t.c.source_id == source_id)
    row = ctx.conn.execute(ledger.for_update(ctx, q) if lock else q).mappings().first()
    if row is None:
        raise Refusal("Nothing is owed to a supplier for that document.", "no_payable")
    return dict(row)

def check_close_item(ctx: Ctx, source_type: str, source_id: str, *, lock: bool = False) -> dict:
    """Every refusal `close_item` raises, without writing (a preview): the item untouched, outstanding equal to its
    amount. Returns the item."""
    item = _item_by_source(ctx, source_type, source_id, lock=lock)
    if item["status"] == "reversed":
        raise Refusal(f"{item['source_number']} is already reversed.", "payable_reversed")
    if (item["status"] != "open" or to_decimal(item["outstanding"]) != to_decimal(item["amount"])
            or to_decimal(item.get("functional_outstanding", item["outstanding"]))
            != to_decimal(item.get("functional_amount", item["amount"]))):
        raise Refusal(f"{item['source_number']} has a payment against it; reverse the payment first.",
                      "payable_touched")
    return item

def close_item(ctx: Ctx, source_type: str, source_id: str) -> dict:
    """Close an untouched item (status reversed, outstanding 0.00) in the caller's transaction, for the reversal of
    its delivery or the cancellation of its bill. The item row is locked here, after the caller's stock heads, and
    checked again under the lock; a touched item is refused. Refused outside an approved commit of core, the stock
    plugin or the purchases plugin, with no independent authority bypass."""
    _authorize(ctx)
    item = check_close_item(ctx, source_type, source_id, lock=True)
    zero = quantize(Decimal(0), ctx.currency)
    res = ctx.conn.execute(supplier_payable.update().where(
        supplier_payable.c.company_id == ctx.company_id, supplier_payable.c.id == item["id"],
        supplier_payable.c.status == "open",
        supplier_payable.c.outstanding == item["outstanding"]).values(
        status="reversed", outstanding=zero, functional_outstanding=zero))
    if res.rowcount != 1:
        raise Refusal("That delivery's payable changed while it was being reversed; nothing was saved.", "conflict")
    audit(ctx, "close_payable", "supplier_payable", item["id"], detail={"number": item["source_number"]})
    return {**item, "status": "reversed", "outstanding": zero, "functional_outstanding": zero}

def take_over_receipt_item(ctx: Ctx, *, item_id: str, supplier_id: str, bill_number: str,
                             total) -> dict:
    """Point one open goods receipt payable item at the bill that names it, in the caller's transaction: only the
    source number moves, from the receipt's number to the bill's number, once, with the same amounts and supplier;
    the source type and id stay on the receipt, so the item's original posting (which the payables figure and every
    supplier payment recheck) is still the receipt's, and the ledger keeps what the receipt posted. The item row
    is locked here, after the caller's chain head, and checked again under the lock; an item that is no longer
    the receipt's open item for this bill and total is refused as stale. The move itself runs through the
    migration's writer, since the runtime role holds no UPDATE on the source columns; the row guard backstops its
    shape. Refused outside an approved commit of core, the stock plugin or the purchases plugin, with no
    independent authority bypass."""
    _authorize(ctx)
    row = ctx.conn.execute(ledger.for_update(ctx, select(supplier_payable).where(
        supplier_payable.c.company_id == ctx.company_id, supplier_payable.c.id == item_id))).mappings().first()
    if row is None:
        raise Refusal("That receipt's payable changed while the bill was being recorded; nothing was saved.",
                      "stale")
    item = dict(row)
    if (item["source_type"] != DELIVERY or item["status"] != "open"
            or item["supplier_id"] != supplier_id or to_decimal(item["outstanding"]) != to_decimal(total)):
        raise Refusal(f"The payable of {item['source_number']} changed; nothing was saved. Ask for a fresh card.",
                      "stale")
    taken = dialect.take_over_payable(ctx.conn, ctx.company_id, item["id"], supplier_id,
                                      str(item["outstanding"]), bill_number)
    if taken != 1:
        raise Refusal(f"The payable of {item['source_number']} changed; nothing was saved. Ask for a fresh card.",
                      "stale")
    audit(ctx, "take_over_payable", "supplier_payable", item["id"],
          detail={"number": bill_number, "receipt": item["source_number"]})
    return {**item, "source_number": bill_number}


def is_held(item: dict, day: date) -> bool:
    """Whether payment must skip the item on `day`: flagged to wait with no release date, or one still ahead.
    On the release date itself payment may take it again, as a supplier whose wait ends that day."""
    if not item.get("on_hold"):
        return False
    release = item.get("hold_until")
    if release is not None and release <= day:
        return False
    return True


def set_hold(ctx: Ctx, *, source_type: str, source_id: str, on: bool, until: date | None) -> dict:
    """Flag or clear the wait on the open item of one source, in the caller's transaction, under `_authorize`.
    The posting stays; only payment waits. A date that has passed is taken as given: the item is then free from
    that date on. One audit row. No posting."""
    _authorize(ctx)
    if until is not None and type(until) is not date:
        raise Refusal("A release date must be a calendar date.", "bad_release_date")
    row = ctx.conn.execute(ledger.for_update(ctx, select(supplier_payable).where(
        supplier_payable.c.company_id == ctx.company_id, supplier_payable.c.source_type == source_type,
        supplier_payable.c.source_id == source_id))).mappings().first()
    if row is None:
        raise Refusal("Nothing is owed to a supplier for that document.", "no_payable")
    item = dict(row)
    if item["status"] != "open":
        raise Refusal(f"{item['source_number']} is {item['status']}, so its wait cannot change.",
                      "payable_not_open")
    res = ctx.conn.execute(supplier_payable.update().where(
        supplier_payable.c.company_id == ctx.company_id, supplier_payable.c.id == item["id"],
        supplier_payable.c.status == "open").values(
        on_hold=bool(on), hold_until=until if on else None))
    if res.rowcount != 1:
        raise Refusal("That payable changed while its wait was being set; nothing was saved.", "conflict")
    audit(ctx, "set_hold", "supplier_payable", item["id"], detail={
        "number": item["source_number"], "on_hold": bool(on),
        "hold_until": until.isoformat() if (on and until is not None) else None})
    return {**item, "on_hold": bool(on), "hold_until": until if on else None}


def apply_credit(ctx: Ctx, *, item_id: str, amount, source_type: str, source_id: str) -> dict:
    """Lower one open item by a supplier credit, in the caller's transaction, under `_authorize`: the books
    currency only, never below zero (a larger amount is a programming error), status `paid` at zero as a payment
    leaves it. One audit row naming the credit. It writes no allocation row: the credit's own table holds them,
    and the plugin's `payable_credits` read gives them back to the payment checks (`credited`)."""
    _authorize(ctx)
    try:
        value = to_amount(amount, ctx.currency)
    except MoneyError as e:
        raise Refusal(f"A credit must be a plain amount in {ctx.currency}: {e}.", "bad_amount") from None
    if value <= 0:
        raise Refusal("A credit must be more than zero.", "bad_amount")
    row = ctx.conn.execute(ledger.for_update(ctx, select(supplier_payable).where(
        supplier_payable.c.company_id == ctx.company_id,
        supplier_payable.c.id == item_id))).mappings().first()
    if row is None:
        raise Refusal("That payable is not in these books.", "no_payable")
    item = dict(row)
    if item["status"] != "open":
        raise Refusal(f"{item['source_number']} is {item['status']}, so no credit can lower it.",
                      "payable_not_open")
    if (item.get("currency") or ctx.currency) != ctx.currency:
        raise Refusal("A credit lowers a bill in the books currency only.", "credit_currency")
    outstanding = to_decimal(item["outstanding"])
    if value > outstanding:
        raise Refusal(f"{item['source_number']} owes {fmt(outstanding, ctx.currency)}; the credit is "
                      f"{fmt(value, ctx.currency)}. A credit never lowers what is owed below zero.",
                      "credit_above_outstanding")
    left = outstanding - value
    functional_left = to_decimal(item["functional_outstanding"]) - value
    res = ctx.conn.execute(supplier_payable.update().where(
        supplier_payable.c.company_id == ctx.company_id, supplier_payable.c.id == item["id"],
        supplier_payable.c.status == "open", supplier_payable.c.outstanding == item["outstanding"],
        supplier_payable.c.functional_outstanding == item["functional_outstanding"]).values(
        outstanding=left, functional_outstanding=functional_left,
        status="paid" if left == 0 else "open"))
    if res.rowcount != 1:
        raise Refusal("That payable changed while the credit was being applied; nothing was saved.", "conflict")
    audit(ctx, "apply_credit", "supplier_payable", item["id"], detail={
        "number": item["source_number"], "amount": format(value, "f"),
        "source_type": source_type, "source_id": source_id})
    return {**item, "outstanding": left, "functional_outstanding": functional_left,
            "status": "paid" if left == 0 else "open"}


def open_items(ctx: Ctx, supplier_id: str, on_or_before: date | None = None, *,
               exclude_held: bool | date = False) -> list[dict]:
    """A supplier's open items oldest first. With `exclude_held`, the ones payment must skip are left out: as of
    today when it is True, as of that date when it is a date."""
    if exclude_held is True:
        day: date | None = ctx.today
    elif type(exclude_held) is date:
        day = exclude_held
    elif exclude_held is False or exclude_held is None:
        day = None
    else:
        raise TypeError("exclude_held is False, True or a date")
    rows = _items(ctx, supplier_id)
    return [{**r, "number": r["source_number"]} for r in rows
            if (on_or_before is None or r["posting_date"] <= on_or_before)
            and (day is None or not is_held(r, day))]


supplier = _supplier
items = _items
authorize = _authorize

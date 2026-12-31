"""Sales business rules. Called by the contracts and by the demo seed.

Money posts only through the core ledger service. Invoice rows are documents
(their status and outstanding change); ledger rows never change.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import re
from typing import Callable, Literal

from sqlalchemy import or_, select

from erpclaw_core import dimensions, ledger, number_lookup, opening_position, outbox
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import Amount, Service, ServiceModel, Shown, card_has_room
from erpclaw_core.money import MAX_INTEGER_DIGITS, canonical, fmt, fmt_qty, fmt_rate, quantize, to_decimal
from erpclaw_core.numbering import next_number
from erpclaw_core.plugins import call_service, is_enabled
from erpclaw_core.previews import record_figures, require_bank_or_clearing

from . import price_lists
from . import tables as t

PAYMENT_TERMS_DAYS = 30
AR, SALES = "1200", "4100"


def invoice_due_date(customer: dict, posting_date: date) -> date:
    """A new invoice's due date: its posting date plus its customer's payment days, or plus the standard
    payment terms when the customer has none. Never before the posting date: with 0 to 365 days that holds
    by itself."""
    days = customer.get("payment_days")
    if days is None:
        days = PAYMENT_TERMS_DAYS
    return posting_date + timedelta(days=days)


NO_LINE_TAX = "No tax on any line."
TAX_OFF_TEXT = "Tax on invoices is not switched on in these books."


@dataclass
class PricedLine:
    item: dict | None
    quantity: Decimal
    rate: Decimal
    amount: Decimal
    text: str | None = None  # a line with no item: its line text, shown where an item name goes
    price_list: str | None = None  # the list that priced the line, else None (a given rate or the item's own)


def price_lines(ctx: Ctx, lines: list[tuple[dict | None, Decimal]],
                rates: list[Decimal | None] | None = None,
                currency: str | None = None,
                line_accounts: list[dict | None] | None = None,
                customer_id: str | None = None,
                deductions: list | None = None) -> tuple[list[PricedLine], Decimal]:
    """The one price rule of every sales document: each line at the rate given for it (said by the person, or
    stored by an order, a quote or a repeating invoice), else at the customer's price list rate for the item when
    the call names a customer whose list prices it, else at the item's rate. (A foreign invoice states every
    rate: there is no list price in foreign money.) Amounts round at the invoice currency's scale.
    A line with no item is `(None, amount)` with its entry in `line_accounts`
    (`{"account": row, "note": text or None}`): quantity 1, rate and amount the rounded amount, its text the
    note or the account's name. Each of `deductions` (a `Deduction`, after the lines) is one more line with no
    item at its amount below zero, the one line that may be negative; the sum counts it."""
    ccy = currency or ctx.currency
    out = []
    for n, (item, qty) in enumerate(lines):
        if item is None:
            assert line_accounts is not None and n < len(line_accounts) and line_accounts[n] is not None
            entry = line_accounts[n]
            text = entry.get("note") or entry["account"]["name"]
            amount = quantize(to_decimal(qty), ccy)
            if amount <= 0:
                raise Refusal(f"The amount for {text} must be more than zero.", "bad_amount")
            out.append(PricedLine(None, Decimal(1), amount, amount, text))
            continue
        q = to_decimal(qty)
        if q <= 0:
            raise Refusal(f"The quantity for {item['name']} must be more than zero.", "bad_quantity")
        if rates is not None and rates[n] is not None:
            rate, priced_by = to_decimal(rates[n]), None
        elif customer_id is not None:
            rate, priced_by = price_lists.list_rate(ctx, customer_id, item["id"])
        else:
            rate, priced_by = to_decimal(item["standard_rate"]), None
        out.append(PricedLine(item, q, rate, quantize(q * rate, ccy), price_list=priced_by))
    for d in deductions or []:
        amount = quantize(to_decimal(d.amount), ccy)
        assert amount < 0, "a deduction takes money off"
        out.append(PricedLine(None, Decimal(1), amount, amount, d.note))
    return out, sum((x.amount for x in out), Decimal("0"))


def account_line_text(note: str | None, account_name: str | None, inv: dict) -> str:
    """A line with no item as the reads show it: its note; without one, its account's name; for an opening
    invoice without either, the opening text built from its old number and original date."""
    if note:
        return note
    if account_name:
        return account_name
    return f"Opening balance, {inv['old_number']} of {inv['original_date']:%d %b %Y}"


def convert_to_books(ctx: Ctx, foreign: Decimal, invoice_currency: str, rate_spelling: str) -> Decimal:
    """A foreign amount in books money: round_half_up(foreign x rate) at the books scale, through
    `currency.convert`, so the card, the stored rows and the posting convert one way."""
    out = call_service(ctx, "sales", "currency.convert", {
        "amount": {"value": format(to_decimal(foreign), "f"), "currency": invoice_currency},
        "rate": rate_spelling, "currency": ctx.currency})
    return to_decimal(out["value"]["value"])


# ---------------------------------------------------------------- invoice taxes

def tax_on(ctx: Ctx) -> bool:
    """Whether these books work out tax: the tax plugin is enabled here."""
    return is_enabled(ctx.conn, "tax")


def planned_tax() -> Refusal:
    return Refusal(TAX_OFF_TEXT, "planned", capability="planned.tax")


@dataclass
class TaxedLine:
    """One document line's tax: its base and one entry per tax (tax_id, name, base, amount)."""
    base: Decimal
    taxes: list


@dataclass
class InvoiceTax:
    """The tax on an invoice's lines, as its card shows and its posting carries it: per line (`by_no`, keyed by
    the 1-based line number) and per tax (`by_tax`, ordered by name). `total` is what the customer owes
    (untaxed plus the tax); `excluded` is the tax added on top (price-included taxes stay inside the net).
    A tax that comes to 0.00 (a 0% rate) stays on its line in `by_no`, so its rows are stored and the document
    shows it, but not in `by_tax`: it posts no ledger line, and the card's books are the posting."""
    by_no: dict
    by_tax: list
    untaxed: Decimal
    total: Decimal
    excluded: Decimal
    on: bool
    stored_ids: list
    rate_ids: list
    notes: TaxNotes | None = None


@dataclass
class TaxNotes:
    """What the tax app said about the choice of each line's tax, in the words the owner reads: `ask` needs the
    owner's Yes, also within a posting limit; `tell` goes into the answer of the action; `rows` are the rows of the
    card that name the reason of a line without a tax, or the source of a tax at 0%."""
    ask: list
    tell: list
    rows: list
    sources: list = field(default_factory=list)  # where each line's tax came from, in line order


@dataclass
class TaxFacts:
    """What an invoice says to the tax app beside the tax names of its lines: for each line (in line order) that
    the words are "no tax", and where its price came from (own, said, listed or kept); with the kind of document
    a kept price comes from. Handing this on is what lets the tax app choose the tax of each line."""
    no_tax: list
    price_from: list
    kept_from: str = "order"
    place: str = "invoice"  # where the sale is made: an invoice, a till or the web shop
    place_taxes: list = field(default_factory=list)  # the till's own taxes, by name
    labels: list | None = None  # what the caller calls each line that has no item (in line order); else its text


NAMED_LINES = 5  # lines named in the words of one kind, then "and N more"


def kept_price_from(listed: str | None) -> str:
    """Where the rate of an order or quote line came from, as the tax app reads it: a rate that the customer's price
    list gave stays a list price; any other kept rate, an old line with no mark too, is compared with the item's own
    price."""
    return "kept_listed" if listed == "yes" else "kept"


def named_taxes(value):
    """The tax names as sent for one place: null and an empty list name none. A blank name is refused, never
    dropped, so that it is not read as no tax."""
    if value is None or value == []:
        return None
    names = value if isinstance(value, list) else [value]
    if any(n is None or isinstance(n, str) and not n.strip() for n in names):
        raise ValueError("A tax name is blank. Name the tax, or leave it out.")
    return value


def _clean_names(names) -> list[str]:
    return [n.strip() for n in (names or []) if n.strip()]


def split_discount(ctx: Ctx, nets: list[Decimal], money: Decimal,
                   currency: str | None = None) -> list[Decimal]:
    """Each line's share of a creation discount, in line order: cumulative rounding (round(money x prefix/net)),
    so the shares add to the money exactly and no share leaves its line negative. Shares round at the invoice
    currency's scale."""
    ccy = currency or ctx.currency
    net = sum((to_decimal(n) for n in nets), Decimal(0))
    money = to_decimal(money)
    if money == 0 or net == 0:
        return [quantize(Decimal(0), ccy) for _ in nets]
    shares, prefix, target = [], Decimal(0), Decimal(0)
    for n in nets:
        prefix += to_decimal(n)
        goal = quantize(money * prefix / net, ccy)
        shares.append(goal - target)
        target = goal
    return shares


def line_discounts(ctx: Ctx, amounts: list[Decimal], deductions: list[bool], money: Decimal,
                   currency: str | None = None) -> list[Decimal]:
    """Each line's share of a discount, in line order, as `split_discount` gives it over the goods lines only: a
    deduction line (one taking a deposit off) gets no share. With no deduction line it is `split_discount`."""
    ccy = currency or ctx.currency
    shares = iter(split_discount(ctx, [a for a, d in zip(amounts, deductions) if not d], money, ccy))
    return [quantize(Decimal(0), ccy) if d else next(shares) for d in deductions]


@dataclass
class Deduction:
    """A line that takes a standing deposit off a final invoice, mirroring the deposit exactly: its line amount
    negated (`amount`, below zero), its account row, its note, the deposit invoice's id, and its stored tax slot
    negated with the same tax version ids (`taxed`; no taxes for an untaxed deposit). Never computed again."""
    account: dict
    note: str
    amount: Decimal
    deposit_invoice_id: str
    taxed: TaxedLine


def merge_deductions(ctx: Ctx, tax: InvoiceTax, discounted: list[Decimal], total: Decimal,
                     deductions: list[Deduction]) -> InvoiceTax:
    """The goods' tax plan with the deductions' stored slots after it: a slot for every line (a goods line with
    no tax gets an empty slot, its base its discounted net); per tax over all slots; the added tax is the goods'
    plus the deductions' taxes that are not price-included (an included one is inside the deduction's amount);
    the total is the goods' total plus each deduction's amount plus its added tax; the untaxed base is the total
    less every tax. The deductions are never sent to `tax.compute`."""
    goods = len(discounted)
    by_no = {n: tax.by_no.get(n) or TaxedLine(discounted[n - 1], []) for n in range(1, goods + 1)}
    for n, d in enumerate(deductions, goods + 1):
        by_no[n] = d.taxed
    slots = [by_no[n] for n in sorted(by_no)]
    by_tax = _by_tax(slots)
    included = _price_included(ctx, sorted({item["tax_id"] for d in deductions for item in d.taxed.taxes}))
    added = sum((item["amount"] for d in deductions for item in d.taxed.taxes
                 if not included.get(item["tax_id"])), Decimal(0))
    goods_total = tax.total if tax.by_tax else total
    goods_added = tax.excluded if tax.by_tax else Decimal(0)
    new_total = goods_total + sum((d.amount for d in deductions), Decimal(0)) + added
    taxed = sum((item["amount"] for item in by_tax), Decimal(0))
    return InvoiceTax(by_no, by_tax, new_total - taxed, new_total, goods_added + added, tax.on or bool(by_tax),
                      [], _rate_ids(slots), tax.notes)


def netted_posting(ctx: Ctx, customer_id: str, amounts: list[Decimal], total: Decimal,
                   deductions: list[Deduction], goods_tax: InvoiceTax | None = None) -> tuple[InvoiceTax, list]:
    """The plan and the posting of an undiscounted goods invoice that takes deductions off, as its create-and-submit
    posts it: what a card shows before the invoice is written. The goods are untaxed unless `goods_tax` is their
    tax plan (`total` is then still their amounts' sum, before tax)."""
    plan = merge_deductions(ctx, goods_tax or InvoiceTax({}, [], total, total, Decimal(0), tax_on(ctx), [], []),
                            amounts, total, deductions)
    lines = [*amounts, *(d.amount for d in deductions)]
    numbers = list(range(1, len(lines) + 1))
    bases = sale_leg_bases(lines, plan.by_no if plan.by_tax else None, numbers) or lines
    flags = [False] * len(amounts) + [True] * len(deductions)
    posting = invoice_posting_lines(
        ctx, customer_id, plan.total, plan.untaxed if plan.by_tax else None, plan.by_tax,
        line_bases=bases, line_tags=[None] * len(lines),
        line_accounts=[None] * len(amounts) + [d.account["id"] for d in deductions], line_deductions=flags)
    return plan, posting


def creation_discount_ccy(ctx: Ctx, net: Decimal, percent: Decimal | None,
                        amount, currency: str) -> tuple[Decimal | None, Decimal | None, Decimal]:
    """A creation-path discount in the invoice currency, for a foreign invoice (no discounts file changes
    here, so the books-currency `discounts.creation_discount` keeps its shape and the foreign
    spelling lives here): (percent stored or null, money off or null, total). Exactly one of percent or
    amount when a discount is given; neither means no discount. 0 < percent < 100 and 0 < amount < net,
    all in the invoice currency."""
    from erpclaw_core.money import MoneyError, to_amount
    net = to_decimal(net)
    if percent is not None and amount is not None:
        raise Refusal("Give either discount_percent or discount_amount, not both.", "discount_both")
    if percent is None and amount is None:
        return None, None, net
    if percent is not None:
        p = to_decimal(percent)
        if p <= 0 or p >= 100:
            raise Refusal("The discount percent must be more than 0 and less than 100.", "discount_bad_percent",
                          field="discount_percent")
        money = quantize(net * p / 100, currency)
        if money <= 0:
            raise Refusal(f"A discount of {fmt_qty(p)}% on {fmt(net, currency)} {currency} comes to nothing "
                          "at the currency's smallest unit.", "discount_bad_percent", field="discount_percent")
        if money >= net:
            raise Refusal(f"The discount ({fmt(money, currency)} {currency}) must be less than the net "
                          f"({fmt(net, currency)} {currency}).", "discount_exceeds_total",
                          field="discount_percent")
        return p, money, net - money
    try:
        fixed = to_amount(amount, currency)
    except MoneyError as e:
        raise Refusal(f"The discount must be a plain amount in {currency}: {e}.",
                      "discount_exceeds_total") from None
    if fixed <= 0:
        raise Refusal(f"The discount must be more than zero and less than the net "
                      f"({fmt(net, currency)} {currency}).", "discount_exceeds_total",
                      field="discount_amount")
    if fixed >= net:
        raise Refusal(f"The discount ({fmt(fixed, currency)} {currency}) must be less than the net "
                      f"({fmt(net, currency)} {currency}).", "discount_exceeds_total",
                      field="discount_amount")
    return None, fixed, net - fixed


def _price_included(ctx: Ctx, tax_ids: list[str]) -> dict[str, bool]:
    """Each stored tax's price-included flag, for splitting the added tax from the included one."""
    return {tid: bool(row["price_included"]) for tid, row in _tax_rates(ctx, tax_ids).items()}


def _by_tax(slots: list[TaxedLine], *, keep_zero: bool = False) -> list[dict]:
    """Per tax, ordered by name: the taxes the posting carries, one line each. A tax that comes to 0.00 posts
    nothing (the ledger takes no line without a side), so it is left out unless `keep_zero` (the document's
    rows)."""
    agg: dict[str, dict] = {}
    for slot in slots:
        for item in slot.taxes:
            row = agg.setdefault(item["tax_id"], {"tax_id": item["tax_id"], "name": item["name"],
                                                 "base": Decimal(0), "amount": Decimal(0)})
            row["base"] += item["base"]
            row["amount"] += item["amount"]
    return [agg[k] for k in sorted(agg, key=lambda k: agg[k]["name"]) if keep_zero or agg[k]["amount"] != 0]


def by_tax_rows(tax: InvoiceTax) -> list[dict]:
    """The taxes a card shows, ordered by name: all of them, one that comes to 0.00 too (`by_tax` is what posts)."""
    return _by_tax([tax.by_no[n] for n in sorted(tax.by_no)], keep_zero=True)


def has_tax_rows(tax: InvoiceTax | None) -> bool:
    """Whether a line names a tax that was worked out: its rows are stored, even when every tax came to 0.00."""
    return tax is not None and any(slot.taxes for slot in tax.by_no.values())


def _rate_ids(slots) -> list[str]:
    """Every tax on the stored lines, 0.00 ones too, sorted: the rate rows a card reads."""
    return sorted({item["tax_id"] for slot in slots for item in slot.taxes})


def plan_invoice_tax(ctx: Ctx, customer_id: str, priced: list, day: date,
                     nets: list[Decimal], names: list[list[str]],
                     currency: str | None = None, facts: TaxFacts | None = None) -> InvoiceTax:
    """The tax on priced lines at their discounted nets: `tax.compute` when a line names taxes (its refusals pass
    through; naming taxes while the plugin is off is the planned reply), otherwise today's untaxed plan. An
    exempt customer computes no tax, whatever was named. `priced` carries the quantities, `nets` the taxable
    base of each line (net less its discount share), `names` each line's tax names. Bases and amounts round at
    the invoice currency's scale, so a foreign invoice keeps its tax in its own money.
    An invoice that hands on its `facts` always asks the tax app (when it is on), also when no line names a tax:
    each line then takes the tax of its item, or the normal tax of the books, and the plan carries the words of
    each doubt (`notes`)."""
    ccy = currency or ctx.currency
    on = tax_on(ctx)
    cleaned = [_clean_names(n) for n in names]
    # a till's own taxes are named for each line that does not say "no tax": with the tax app off, that is the
    # planned reply
    names_taxes = any(cleaned) or (facts is not None and bool(facts.place_taxes) and not all(facts.no_tax))
    if not names_taxes and (facts is None or not on):
        untaxed = sum((quantize(n, ccy) for n in nets), Decimal(0))
        return InvoiceTax({}, [], untaxed, untaxed, Decimal(0), on, [], [])
    lines = []
    for n, (p, net, tax) in enumerate(zip(priced, nets, cleaned), 1):
        line = {"line": n, "net": format(to_decimal(net), "f"), "quantity": format(to_decimal(p.quantity), "f"),
                "taxes": tax}
        if facts is not None:
            line["no_tax"] = bool(facts.no_tax[n - 1])
            if p.item is not None:
                line["item_id"] = p.item["id"]
                line["rate"] = format(to_decimal(p.rate), "f")
                line["price_from"] = facts.price_from[n - 1]
            elif p.text:
                line["label"] = _line_label(p, facts, n)[:200]
        lines.append(line)
    request = {"customer_id": customer_id, "document": "invoice", "date": day.isoformat(), "currency": ccy,
               "lines": lines}
    if facts is not None:
        request |= {"place": facts.place, "kept_from": facts.kept_from}
        if facts.place == "till":
            request["place_taxes"] = list(facts.place_taxes)
    try:
        out = call_service(ctx, "sales", "tax.compute", request)
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        raise planned_tax() from None
    by_no = {}
    for n, slot in enumerate(out["lines"], 1):
        by_no[n] = TaxedLine(quantize(to_decimal(slot["base"]), ccy), [
            {"tax_id": item["tax_id"], "name": item["tax"],
             "base": quantize(to_decimal(item["base"]), ccy),
             "amount": quantize(to_decimal(item["amount"]), ccy)} for item in slot["taxes"]])
    by_tax = _by_tax([by_no[n] for n in sorted(by_no)])
    included = _price_included(ctx, [item["tax_id"] for item in by_tax])
    excluded = sum((item["amount"] for item in by_tax if not included.get(item["tax_id"])), Decimal(0))
    plan = InvoiceTax(by_no, by_tax, quantize(to_decimal(out["untaxed"]), ccy),
                      quantize(to_decimal(out["total"]), ccy), excluded, True,
                      [], [item["tax_id"] for item in _by_tax(list(by_no.values()), keep_zero=True)])
    if facts is not None:
        plan.notes = tax_notes(out, [p.item["name"] if p.item is not None else _line_label(p, facts, n)
                                     for n, p in enumerate(priced, 1)], [p.item is not None for p in priced])
    return plan


def _line_label(p: PricedLine, facts: TaxFacts, n: int) -> str:
    """How the words call a line that has no item: what the caller named it, else its text."""
    named = facts.labels[n - 1] if facts.labels is not None else None
    return named or p.text or ""


def _capped(words: list[dict]) -> list[dict]:
    """The words of the lines, each text once; of one kind at most NAMED_LINES, then one word that counts the
    rest."""
    seen: set[str] = set()
    per_code: dict[str, int] = {}
    out, more = [], {}
    for word in words:
        if word["text"] in seen:
            continue
        seen.add(word["text"])
        per_code[word["code"]] = per_code.get(word["code"], 0) + 1
        if per_code[word["code"]] <= NAMED_LINES:
            out.append(word)
        else:
            more[word["code"]] = more.get(word["code"], 0) + 1
    for code, n in more.items():
        out.append({"code": code, "text": f"And {n} more of the same kind.", "figures": []})
    return out


def _labels(labels: list[str]) -> str:
    named = ", ".join(labels[:NAMED_LINES])
    return named if len(labels) <= NAMED_LINES else f"{named} and {len(labels) - NAMED_LINES} more"


SOURCE_WORDS = {"item": "from the item", "books": "from the normal tax of the books", "said": "as named",
                "till": "from the till", "shop": "as the web shop charged it"}
NO_TAX_REASONS = {"exempt": "the customer is exempt", "no_tax": "as named", "item": "the item holds no tax"}


def tax_notes(out: dict, labels: list[str], items: list[bool] | None = None) -> TaxNotes:
    """The words of an answer of `tax.compute` that chose the tax of each line: what asks, what is told, and the
    card rows. A line that misses its tax has the lasting way as a row. A line without a tax has its reason as a
    row when another line has one. A tax that comes to nothing names where it came from. `items` says for each
    line whether it has an item: a line that has none (labour, time, postage) is told to set the normal tax."""
    ask = [w for w in out.get("ask") or []]
    tell: list[dict] = []
    lines = out["lines"]
    line_asks = [w for ln in lines for w in ln.get("ask") or []]
    line_tells = [w for ln in lines for w in ln.get("tell") or []]
    ask += _capped(line_asks)
    tell += _capped(line_tells) + [w for w in out.get("tell") or []]
    rows: list[tuple[str, str]] = []
    has_item = items if items is not None else [True] * len(lines)
    missing = [(label, ln, kind) for label, ln, kind in zip(labels, lines, has_item) if ln.get("source") == "missing"]
    for label, _, kind in missing[:NAMED_LINES]:
        rows.append(("No tax", f"{label}: no tax is set. Give all items that have no tax yet a tax, " + (
            "or 'no tax', with set_item_tax." if kind else "or set the normal tax of these books with set_item_tax.")))
    if len(missing) > NAMED_LINES:
        rows.append(("No tax", f"And {len(missing) - NAMED_LINES} more items have no tax set."))
    if any(ln["taxes"] for ln in lines):
        reasons = [(label, NO_TAX_REASONS[ln["source"]]) for label, ln in zip(labels, lines)
                   if not ln["taxes"] and ln.get("source") in NO_TAX_REASONS]
        rows += [("No tax", f"{label} ({reason})") for label, reason in reasons[:NAMED_LINES]]
        if len(reasons) > NAMED_LINES:
            rows.append(("No tax", f"And {len(reasons) - NAMED_LINES} more lines have no tax."))
    zero = {item["tax"] for item in out["by_tax"] if to_decimal(item["amount"]) == 0}
    for name in sorted(zero):
        by_how: dict[str, list[str]] = {}
        for label, ln in zip(labels, lines):
            if any(item["tax"] == name for item in ln["taxes"]):
                by_how.setdefault(SOURCE_WORDS.get(ln.get("source") or "", "as named"), []).append(label)
        for how, named in by_how.items():
            rows.append(("Tax source", f"{name}, {how}: {_labels(named)}"))
    return TaxNotes(ask, tell, rows, [ln.get("source") for ln in lines])


def _in_money(sh: Shown, currency: str | None, put) -> None:
    """Do `put` with the card in the money of the words: a foreign invoice's words carry figures in its own money, and
    each is recorded with that money."""
    books = sh.currency
    sh.currency = currency or books
    try:
        put()
    finally:
        sh.currency = books


def show_tax_asks(sh: Shown, notes: TaxNotes | None, *, home: bool, known: tuple = (),
                  currency: str | None = None) -> None:
    """The words that ask for the owner's Yes, as warnings of the card (a text the card has already is left out).
    A foreign invoice's figures are in its own money (`currency`) and are recorded in it."""
    for word in notes.ask if notes is not None else []:
        if word["text"] in known:
            continue

        def put(word=word):
            record_figures(sh, word["figures"])
            sh.warning(word["text"])
        _in_money(sh, None if home else currency, put)


def show_tax_notes(sh: Shown, notes: TaxNotes | None, *, home: bool, currency: str | None = None) -> None:
    """The rows that give the reason of a line without a tax, the source of a tax at 0%, and the lasting way for a
    line that misses its tax; then the sentences that the answer carries, as "Tax note" rows. The label "Tax" is
    not used: a row of that label is read as a tax of the document."""
    if notes is None:
        return
    for label, text in notes.rows:
        sh.line(label, text)
    for word in notes.tell:
        def put(word=word):
            record_figures(sh, word["figures"])
            sh.line("Tax note", word["text"])
        _in_money(sh, None if home else currency, put)


def answer_tax_words(sh: Shown, notes: TaxNotes | None, currency: str, number: str) -> tuple[str, list[str]]:
    """The sentences of an answer from the words that are told, and their figures as the answer lists them (each
    figure also in the amounts of the result, named)."""
    if notes is None or not notes.tell:
        return "", []
    shown = []
    for word in notes.tell:
        for figure in word["figures"]:
            value = to_decimal(figure)
            text = fmt(value, currency) if value == quantize(value, currency) else fmt_rate(value, currency)
            sh.amounts.append(Amount("tax_note", number, format(value, "f"), currency,
                                     "amount" if value == quantize(value, currency) else "unit_price"))
            shown.append(text)
    return " ".join(word["text"] for word in notes.tell), shown


NO_TAX_ON_INVOICE = "This invoice adds no tax. If tax is due, name it and ask for a new card."
# what a draft is told about the tax it stored, and what asks of the choice of the tax is kept for it
DRAFT_TELLS = ("set_later", "not_items_tax", "books_tax", "books_none", "own_price")
DRAFT_ASKS = ("two_rates", "form_guessed")


def _draft_compute(ctx: Ctx, request: dict, lines: list[dict]) -> list[dict | None]:
    """The answer of `tax.compute` for each line of a draft, in line order. A refusal of the whole is tried again
    one line at a time, so that the line that refuses is None and the others still answer."""
    try:
        return list(call_service(ctx, "sales", "tax.compute", request | {"lines": lines})["lines"])
    except Refusal:
        pass
    out: list[dict | None] = []
    for line in lines:
        try:
            out.append(call_service(ctx, "sales", "tax.compute", request | {"lines": [line]})["lines"][0])
        except Refusal:
            out.append(None)
    return out


def _tax_by_name(rows) -> dict[str, Decimal]:
    """The amount of each tax on a line, by the name of the tax."""
    out: dict[str, Decimal] = {}
    for row in rows:
        out[row["name"].casefold()] = out.get(row["name"].casefold(), Decimal(0)) + row["amount"]
    return out


def draft_tax_notes(ctx: Ctx, inv: dict, lines: list[dict], stored: InvoiceTax | None, discounted: list[Decimal],
                    labels: list[str]) -> TaxNotes | None:
    """The words of a draft's submission about its tax, as an invoice of its day has them. The stored rows stay:
    they are what posts. The tax app is asked twice: once as if the draft named the stored taxes on a line that has
    them and nothing on a line that has none, and once with no tax named, to see what the books would choose. A
    line whose stored tax is what the books choose has the words of that choice (the normal tax of the books, the
    own price, a form that was guessed, two rates); a line whose stored tax is another one is told so. A line
    without a tax that its item holds one for, or that nothing gives one, asks (all of the invoice at once when no
    line has a tax); a line whose answer is a refusal asks too, as it cannot be shown to be right. An item that took
    its tax after the day of the draft is told. A customer who is exempt now while the draft charges a tax asks.
    Nothing for a draft with a line that has no item, or with the tax app off."""
    if not tax_on(ctx) or not lines or any(ln["item_id"] is None for ln in lines):
        return None
    ccy = inv["currency"] or ctx.currency
    slots = []
    named_lines, fresh_lines = [], []
    for pos, ln in enumerate(lines, 1):
        slot = stored.by_no.get(ln["line_no"] if ln["line_no"] is not None else pos) if stored is not None else None
        slots.append(slot.taxes if slot is not None else [])
        line = {"line": pos, "net": format(to_decimal(discounted[pos - 1]), "f"),
                "quantity": format(to_decimal(ln["quantity"]), "f"), "item_id": ln["item_id"],
                "rate": format(to_decimal(ln["rate"]), "f"), "price_from": "said"}
        named_lines.append(line | {"taxes": sorted({item["name"] for item in slots[-1]})})
        fresh_lines.append(line | {"taxes": []})
    request = {"customer_id": inv["customer_id"], "document": "invoice", "date": inv["posting_date"].isoformat(),
               "currency": ccy, "place": "invoice"}
    named = _draft_compute(ctx, request, named_lines)
    fresh = _draft_compute(ctx, request, fresh_lines)
    ask: list[dict] = []
    tell: list[dict] = []
    lacking: list[tuple[int, str]] = []
    for pos, (label, taxes, got, free) in enumerate(zip(labels, slots, named, fresh), 1):
        if got is None:  # the tax app refuses for this line: a line without a tax is not shown to be right
            if not taxes:
                lacking.append((pos, label))
            continue
        if not taxes:
            # no tax is stored, and none posts: only the words that are true of no tax are given, never those of a
            # tax that the books would choose now and that this line does not charge
            tell += [w for w in got.get("tell") or []
                     if w["code"] in ("set_later", "books_none") or (w["code"] == "own_price" and not got["taxes"])]
            if got.get("source") == "missing" or (got.get("source") in ("item", "books") and got["taxes"]):
                lacking.append((pos, label))
            continue
        words = got
        if free is not None and sorted({item["name"].casefold() for item in taxes}) == sorted(
                {item["tax"].casefold() for item in free["taxes"]}):
            words = free  # the stored tax is what the books choose: the words of that choice
        # the sentence on the item's own price names the tax that the books work out now: it stays only when that is
        # the tax stored on the line, else the card would show a figure that is not on the invoice
        same_tax = _tax_by_name(item for item in taxes) == _tax_by_name(
            {"name": t["tax"], "amount": to_decimal(t["amount"])} for t in words.get("taxes") or [])
        tell += [w for w in words.get("tell") or [] if w["code"] in DRAFT_TELLS
                 and (w["code"] != "own_price" or same_tax)]
        ask += [w for w in words.get("ask") or [] if w["code"] in DRAFT_ASKS]
    if lacking:
        if not any(slots):
            ask.append({"code": "no_tax_on_invoice", "text": NO_TAX_ON_INVOICE, "figures": []})
        else:
            ask += _capped([{"code": "missing", "figures": [],
                             "text": f"No tax on {label} (line {pos}). If tax is due, name it and ask for a new "
                                     "card."} for pos, label in lacking])
    charged: dict[str, Decimal] = {}
    for taxes in slots:
        for item in taxes:
            charged[item["name"]] = charged.get(item["name"], Decimal(0)) + item["amount"]
    if any(w["code"] == "exempt_named" for got in named if got is not None for w in got.get("ask") or []) and any(
            amount != 0 for amount in charged.values()):
        who = customer_name(ctx, inv["customer_id"])
        shown = [(name, amount) for name, amount in sorted(charged.items()) if amount != 0]
        words = " and ".join(f"{name} {fmt(amount, ccy)}" for name, amount in shown)
        ask.append({"code": "exempt_now", "figures": [format(amount, "f") for _, amount in shown],
                    "text": f"{who} is exempt now, and this draft charges {words}. To leave it out, cancel the "
                            "draft and make a new invoice."})
    return TaxNotes(_capped(ask), _capped(tell), [])


def check_tax_names(ctx: Ctx, customer_id: str, day: date, names: list[str]) -> None:
    """Refuse a name that is no tax in these books, in the words `tax.compute` has for it on a line. No line takes
    these names, so a tax that is not for a sale or not valid on the day passes. An exempt customer's names are not
    looked at, and with the plugin off there is no tax to look them up in."""
    for name in names:  # one at a time: the compute stops at the first name it refuses
        try:
            call_service(ctx, "sales", "tax.compute", {
                "customer_id": customer_id, "document": "invoice", "date": day.isoformat(),
                "lines": [{"line": 1, "net": "0", "quantity": "1", "taxes": [name]}]})
        except Refusal as exc:
            if exc.code not in ("tax_not_for_sale", "tax_expired", "plugin_not_enabled"):
                raise


def _tax_rates(ctx: Ctx, tax_ids) -> dict[str, dict]:
    """The named rates through the tax plugin's declared read, by id. A tax read that is not there answers
    no rates, as the absent rate table did."""
    ids = sorted(set(tax_ids))
    if not ids:
        return {}
    try:
        rows = call_service(ctx, "sales", "tax.rates_by_id", {"rate_ids": ids})["rows"]
    except Refusal as exc:
        if exc.code == "plugin_not_enabled":
            return {}
        raise
    return {row["id"]: row for row in rows}


def _active_tax_names(ctx: Ctx) -> list[str]:
    """The active sale and both taxes valid today, sorted, each name once: the choices an unmatched tax name on an
    invoice or a credit note comes back with. A purchase tax is never offered."""
    try:
        return call_service(ctx, "sales", "tax.choices_on",
                            {"date": ctx.today.isoformat(), "side": "sale"})["names"]
    except Refusal as exc:
        if exc.code == "plugin_not_enabled":
            return []
        raise


def _tax_accounts(ctx: Ctx, by_tax: list[dict]) -> list[tuple[str, dict]]:
    """Each tax's liability account id with its totals, ordered by tax name. The account comes through the
    tax plugin's declared rate read."""
    try:
        rows = call_service(ctx, "sales", "tax.rates_by_id",
                            {"rate_ids": sorted({item["tax_id"] for item in by_tax})})["rows"]
    except Refusal as exc:
        if exc.code == "plugin_not_enabled":
            raise planned_tax() from None
        raise
    by_id = {row["id"]: row for row in rows}
    out = []
    for item in sorted(by_tax, key=lambda item: item["name"]):
        row = by_id.get(item["tax_id"])
        if row is None:
            names = _active_tax_names(ctx)
            raise Refusal(f"I can't find a tax called '{item['name']}'.", "tax_unknown", options=names,
                          field="tax", choices=[{"label": n, "ref": n} for n in names])
        out.append((row["liability_account_id"], item))
    return out


def output_tax_lines(ctx: Ctx, by_tax: list[dict], *, currency: str | None = None,
                     rate: Decimal | None = None, functionals: list[Decimal] | None = None) -> list:
    """One output-tax credit per tax to its own liability account, ordered by tax name. A foreign invoice converts
    each tax like a sales line: `functionals` carries the converted books figure per tax, in `by_tax` order."""
    if not by_tax:
        return []
    if currency is None or currency == ctx.currency:
        # a tax below zero (the deposits a final invoice takes off) debits its liability
        return [ledger.Line(account_id, credit=item["amount"]) if item["amount"] > 0
                else ledger.Line(account_id, debit=-item["amount"])
                for account_id, item in _tax_accounts(ctx, by_tax) if item["amount"] != 0]
    assert rate is not None and functionals is not None and len(functionals) == len(by_tax)
    zero = quantize(Decimal(0), ctx.currency)
    funcs = dict(zip((item["tax_id"] for item in by_tax), functionals))
    return [ledger.Line(account_id, credit=item["amount"], currency=currency, rate=rate,
                        functional_debit=zero, functional_credit=funcs[item["tax_id"]])
            for account_id, item in _tax_accounts(ctx, by_tax) if item["amount"] != 0]


def credit_tax_lines(ctx: Ctx, by_tax: list[dict]) -> list:
    """One tax debit per tax to its own liability account, ordered by tax name: the mirror of an invoice's. A tax
    below zero (a whole credit of a final invoice puts its deposits' tax back) credits its liability."""
    return [ledger.Line(account_id, debit=item["amount"]) if item["amount"] > 0
            else ledger.Line(account_id, credit=-item["amount"])
            for account_id, item in _tax_accounts(ctx, by_tax) if item["amount"] != 0] if by_tax else []


def store_tax_lines(ctx: Ctx, voucher_type: str, voucher_id: str, posting_date: date, owner_type: str,
                    slots: list[tuple[int, str, TaxedLine]], direction: str, sign: int = 1,
                    currency: str | None = None) -> None:
    """The link and report rows for a voucher's taxes, through `tax.store`: once per voucher, in the commit,
    after the posting. Nothing to store means no call. A credit note stores negated rows (`sign=-1`). A foreign
    invoice stores its tax in its own money, rows labelled with the invoice currency, as bills do."""
    taxed = [(no, lid, slot) for no, lid, slot in slots if slot.taxes]
    if not taxed:
        return
    ccy = currency or ctx.currency
    call_service(ctx, "sales", "tax.store", {
        "voucher_type": voucher_type, "voucher_id": voucher_id,
        "posting_date": posting_date.isoformat(), "direction": direction, "currency": ccy,
        "lines": [{"line_no": no, "line_id": lid, "owner_type": owner_type,
                   "taxes": [{"tax_id": item["tax_id"],
                              "base": canonical(sign * item["base"], ccy),
                              "amount": canonical(sign * item["amount"], ccy)}
                             for item in slot.taxes]} for no, lid, slot in taxed]})


def read_stored_tax(ctx: Ctx, voucher_type: str, voucher_id: str, total: Decimal) -> InvoiceTax | None:
    """The stored tax of a voucher through the tax plugin's declared stored-lines read: no recompute. No
    rows means no taxes. The untaxed base is the stored total less the stored tax."""
    try:
        rows = call_service(ctx, "sales", "tax.stored_lines",
                            {"voucher_type": voucher_type, "voucher_id": voucher_id})["rows"]
    except Refusal as exc:
        if exc.code == "plugin_not_enabled":
            return None
        raise
    if not rows:
        return None
    included = {r["tax_rate_id"]: bool(r["price_included"]) for r in rows if r["kind"] == "tax"}
    by_no: dict[int, TaxedLine] = {}
    for row in sorted((r for r in rows if r["kind"] == "tax"), key=lambda r: (r["line_no"], r["tax_rate_id"])):
        slot = by_no.setdefault(row["line_no"], TaxedLine(Decimal(0), []))
        slot.taxes.append({"tax_id": row["tax_rate_id"], "name": row["name"],
                           "base": to_decimal(row["base"]), "amount": to_decimal(row["amount"])})
    for slot in by_no.values():
        slot.taxes.sort(key=lambda item: item["name"])
        # the line's sales leg: an excluded item's base is the line base; with included tax only,
        # the first item's base is the line base for the usual one-tax line
        plain = [item for item in slot.taxes if not included.get(item["tax_id"])]
        slot.base = sum((item["base"] for item in (plain[:1] or slot.taxes[:1])), Decimal(0))
    by_tax = _by_tax([by_no[n] for n in sorted(by_no)])
    excluded = sum((item["amount"] for item in by_tax if not included.get(item["tax_id"])), Decimal(0))
    taxed = sum((item["amount"] for item in by_tax), Decimal(0))
    return InvoiceTax(by_no, by_tax, to_decimal(total) - taxed, to_decimal(total), excluded, True,
                      sorted(r["id"] for r in rows), _rate_ids(by_no.values()))


class InvoiceTaxIn(ServiceModel):
    voucher_type: Literal["sales_invoice", "sales_credit_note"]
    voucher_id: str


class InvoiceTaxRow(ServiceModel):
    name: str
    base: str
    amount: str
    included: bool = False
    rate: str | None = None


class InvoiceTaxOut(ServiceModel):
    taxes: list[InvoiceTaxRow]
    untaxed: str
    total: str
    currency: str


def invoice_tax_fn(ctx: Ctx, inp: InvoiceTaxIn) -> dict:
    """The stored tax of one invoice or credit note, one row per rate in the
    invoice currency: `read_stored_tax` as a read service for the documents
    plugin. Each row also tells whether the tax is included in the price (the
    rate's `price_included`) and its percent rate (the rate table's `rate`,
    null for a fixed amount). No rows means no taxes. Credit notes store
    negated rows, returned here as the positive amounts the document shows."""
    table = t.invoice if inp.voucher_type == "sales_invoice" else t.credit_note
    row = ctx.conn.execute(select(table).where(
        table.c.company_id == ctx.company_id, table.c.id == inp.voucher_id)).mappings().first()
    if row is None:
        raise Refusal(f"I can't find invoice '{inp.voucher_id}'.", "invoice_unknown")
    currency, total = row["currency"], to_decimal(row["total"])
    stored = read_stored_tax(ctx, inp.voucher_type, inp.voucher_id, total)
    if stored is None or not has_tax_rows(stored):
        spelling = canonical(total, currency)
        return {"taxes": [], "untaxed": spelling, "total": spelling, "currency": currency}
    # one row per stored rate, a 0% rate too: the document shows every tax the lines carry
    stored.by_tax = _by_tax([stored.by_no[n] for n in sorted(stored.by_no)], keep_zero=True)
    flags: dict[str, tuple[bool, str | None]] = {
        tid: (bool(row["price_included"]), row["rate"])
        for tid, row in _tax_rates(ctx, [item["tax_id"] for item in stored.by_tax]).items()}
    if inp.voucher_type == "sales_credit_note":
        positives = [{"name": item["name"], "base": -item["base"], "amount": -item["amount"],
                      "tax_id": item["tax_id"]} for item in stored.by_tax]
        untaxed = total - sum((item["amount"] for item in positives), Decimal(0))
        taxes = [{"name": item["name"], "base": canonical(item["base"], currency),
                  "amount": canonical(item["amount"], currency),
                  "included": flags.get(item["tax_id"], (False, None))[0],
                  "rate": flags.get(item["tax_id"], (False, None))[1]} for item in positives]
        return {"taxes": taxes, "untaxed": canonical(untaxed, currency),
                "total": canonical(total, currency), "currency": currency}
    taxes = [{"name": item["name"], "base": canonical(item["base"], currency),
              "amount": canonical(item["amount"], currency),
              "included": flags.get(item["tax_id"], (False, None))[0],
              "rate": flags.get(item["tax_id"], (False, None))[1]} for item in stored.by_tax]
    return {"taxes": taxes, "untaxed": canonical(stored.untaxed, currency),
            "total": canonical(stored.total, currency), "currency": currency}


INVOICE_TAX = Service("invoice_tax", "read", InvoiceTaxIn, InvoiceTaxOut, invoice_tax_fn)


class SaleTotalsIn(ServiceModel):
    until: date | None = None  # the last day that counts; none: every day


class SaleTotalRow(ServiceModel):
    voucher_type: Literal["sales_invoice", "sales_credit_note"]
    voucher_id: str
    posting_date: str  # ISO day
    currency: str
    total: str  # in the document's own money, as the document shows it; a credit note's too, positive


class SaleTotalsOut(ServiceModel):
    rows: list[SaleTotalRow]


def sale_totals_fn(ctx: Ctx, inp: SaleTotalsIn) -> dict:
    """What each invoice and credit note that is not a draft came to, in its own money, for the tax report's
    line of sales without a tax. An opening invoice is an old balance, not a sale of these books: it is left
    out, and so is a credit note against one. The caller counts a document only when it has a posting."""
    inv, note = t.invoice.c, t.credit_note.c
    until_inv = [inv.posting_date <= inp.until] if inp.until is not None else []
    until_note = [note.posting_date <= inp.until] if inp.until is not None else []
    rows = [{"voucher_type": "sales_invoice", "voucher_id": r.id, "posting_date": r.posting_date.isoformat(),
             "currency": r.currency, "total": format(to_decimal(r.total), "f")}
            for r in ctx.conn.execute(select(inv.id, inv.posting_date, inv.currency, inv.total).where(
                inv.company_id == ctx.company_id, inv.status != "draft", inv.opening.is_(False), *until_inv))]
    opening_invoices = select(inv.id).where(inv.company_id == ctx.company_id, inv.opening.is_(True))
    rows += [{"voucher_type": "sales_credit_note", "voucher_id": r.id, "posting_date": r.posting_date.isoformat(),
              "currency": r.currency, "total": format(to_decimal(r.total), "f")}
             for r in ctx.conn.execute(select(note.id, note.posting_date, note.currency, note.total).where(
                 note.company_id == ctx.company_id, note.invoice_id.not_in(opening_invoices), *until_note))]
    return {"rows": rows}


SALE_TOTALS = Service("sale_totals", "read", SaleTotalsIn, SaleTotalsOut, sale_totals_fn)


def exempt_row_id(ctx: Ctx, customer_id: str) -> str | None:
    """The customer's exemption row, if the books hold one (the compute call reads it too)."""
    try:
        return call_service(ctx, "sales", "tax.exempt_row", {"customer_id": customer_id}).get("id")
    except Refusal as exc:
        if exc.code == "plugin_not_enabled":
            return None
        raise


@dataclass
class CreditTax:
    """The tax a credit note takes off: per credit line (`lines`, in pick order), per tax (`by_tax`, ordered by
    name) and the tax total. Each credited line copies its invoice line's stored taxes, pro-rated by quantity
    with cumulative rounding, so partial credits add to the invoice line's tax exactly. `inside` is, per credit
    line in pick order, the price-included tax already inside its amount; `excluded` is the tax added on top
    (the total less every line's included tax), as an invoice's."""
    lines: list
    by_tax: list
    total: Decimal
    stored_ids: list
    rate_ids: list
    inside: list = field(default_factory=list)
    excluded: Decimal = Decimal(0)
    shown: list = field(default_factory=list)


def _charged_tax_ids(ctx: Ctx, inv: dict) -> set[str] | None:
    """Tax ids the invoice's posting charged: those whose liability account it carries, and those whose stored
    amounts on the invoice add up to 0.00 (such a tax posts no line because there was nothing to post). None
    when the invoice posted nothing. Report rows with an amount alone never prove a charge: an untaxed invoice
    keeps a two-line posting even when `tax_line` rows were seeded for it afterwards.
    A line that takes off a deposit is a line without an item: its tax counts as charged by this rule when the
    taxes of the invoice add up to 0.00."""
    posting_id = ctx.conn.execute(select(m.posting.c.id).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == "sales_invoice",
        m.posting.c.voucher_id == inv["id"])).scalar_one_or_none()
    if posting_id is None:
        return None
    try:
        rows = call_service(ctx, "sales", "tax.stored_lines",
                            {"voucher_type": "sales_invoice", "voucher_id": inv["id"]})["rows"]
    except Refusal as exc:
        if exc.code == "plugin_not_enabled":
            return set()
        raise
    stored_ids = {r["tax_rate_id"] for r in rows}
    sums: dict[str, Decimal] = {}
    for r in rows:
        if r["kind"] == "tax":
            sums[r["tax_rate_id"]] = sums.get(r["tax_rate_id"], Decimal(0)) + to_decimal(r["amount"])
    nothing_to_post = {tid for tid, total in sums.items() if total == 0}
    liabilities = {tid: row["liability_account_id"]
                   for tid, row in _tax_rates(ctx, stored_ids).items()}
    posted = set(ctx.conn.execute(select(m.ledger_entry.c.account_id).where(
        m.ledger_entry.c.posting_id == posting_id)).scalars())
    return nothing_to_post | {tid for tid, aid in liabilities.items() if aid in posted}


def _no_credit_tax(picked: list) -> CreditTax:
    """A credit with no tax to take off: an empty slot and nothing included for each pick."""
    return CreditTax([TaxedLine(Decimal(0), []) for _ in picked], [], Decimal(0), [], [],
                     [Decimal(0) for _ in picked], Decimal(0))


def note_standing(ctx: Ctx, credit_note_id):
    """A credit note still stands: its posting has no reversal posting (an undone credit note's lines, taxes and
    returns leave what was credited, taxed back and returned)."""
    original, reversal = m.posting.alias("note_posting"), m.posting.alias("note_reversal")
    return ~select(reversal.c.id).select_from(original.join(
        reversal, (reversal.c.company_id == original.c.company_id)
        & (reversal.c.reverses_posting_id == original.c.id))).where(
        original.c.company_id == ctx.company_id, original.c.voucher_type == "sales_credit_note",
        original.c.voucher_id == credit_note_id).exists()


def plan_credit_tax(ctx: Ctx, inv: dict, picked: list, so_far: dict, nets: dict | None = None) -> CreditTax:
    """What a credit note takes off in tax: for each pick (position, invoice line, quantity, amount), its invoice
    line's stored taxes pro-rated by quantity, less what earlier standing credit notes (and this note's earlier
    lines) already took back. A line without an item is pro-rated by amount: its share of the line's net less
    its share of the discount (`nets`, by line id), so the last share takes the last cent. Never recomputes:
    posted rates keep their meaning. Only taxes the invoice's posting charged are credited, no more.

    A price-included tax is inside the amount of its credit line, so the taxes inside a line never come to more
    than the line itself: when two of them step at the same cent, the one that comes last by name waits, the
    note stores the smaller tax and the next share takes the cent, as it counts from the stored sum."""
    try:
        stored = call_service(ctx, "sales", "tax.stored_lines",
                              {"voucher_type": "sales_invoice", "voucher_id": inv["id"]})["rows"]
    except Refusal as exc:
        if exc.code == "plugin_not_enabled":
            return _no_credit_tax(picked)
        raise
    if not stored:
        return _no_credit_tax(picked)
    charged = _charged_tax_ids(ctx, inv)
    if not charged:
        return _no_credit_tax(picked)
    per_line: dict[int, list] = {}
    for row in sorted((r for r in stored if r["kind"] == "tax"),
                      key=lambda r: (r["line_no"], r["tax_rate_id"])):
        if row["tax_rate_id"] not in charged:
            continue
        per_line.setdefault(row["line_no"], []).append({
            "tax_id": row["tax_rate_id"], "name": row["name"],
            "base": to_decimal(row["base"]), "amount": to_decimal(row["amount"])})
    if not any(per_line.values()):
        return _no_credit_tax(picked)
    credited_base: dict[tuple[str, str], Decimal] = {}
    credited_tax: dict[tuple[str, str], Decimal] = {}
    cn, cnl = t.credit_note, t.credit_note_line
    standing = [r[0] for r in ctx.conn.execute(select(cn.c.id).where(
        cn.c.company_id == ctx.company_id, cn.c.invoice_id == inv["id"],
        note_standing(ctx, cn.c.id))).all()]
    earlier_all = ctx.conn.execute(select(
        cnl.c.credit_note_id, cnl.c.line_no, cnl.c.invoice_line_id, cnl.c.quantity).where(
        cnl.c.company_id == ctx.company_id, cnl.c.credit_note_id.in_(standing)
        if standing else cnl.c.credit_note_id == "")).all()
    earlier_lines = {(r[0], r[1]): r[2] for r in earlier_all}
    try:
        earlier = call_service(ctx, "sales", "tax.stored_lines_batch",
                               {"vouchers": [{"voucher_type": "sales_credit_note", "voucher_id": cid}
                                             for cid in standing]})["rows"] if standing else []
    except Refusal as exc:
        if exc.code == "plugin_not_enabled":
            earlier = []
        else:
            raise
    has_row: set[tuple[str, int, str]] = set()
    for row in earlier:
        invoice_line_id = earlier_lines.get((row["voucher_id"], row["line_no"]))
        if invoice_line_id is None:
            continue
        has_row.add((row["voucher_id"], row["line_no"], row["tax_rate_id"]))
        # credit notes store negated rows: what came back is the negation
        back = credited_base if row["kind"] == "base" else credited_tax
        key = (invoice_line_id, row["tax_rate_id"])
        back[key] = back.get(key, Decimal(0)) - to_decimal(row["amount"])
    # an earlier note that stands and holds no row for a tax (a note made before such taxes were stored)
    # took its own share of it, by its quantity
    unrowed: dict[tuple[str, str], tuple[Decimal, Decimal]] = {}
    items_of = {ln["id"]: (ln, per_line.get(ln["line_no"] if ln["line_no"] is not None else -1, []))
                for _, ln, _, _ in picked if ln["item_id"] is not None}
    for note_id, line_no, invoice_line_id, note_qty in earlier_all:
        if invoice_line_id not in items_of:
            continue
        ln, items = items_of[invoice_line_id]
        for item in items:
            if (note_id, line_no, item["tax_id"]) not in has_row:
                share = to_decimal(note_qty) / to_decimal(ln["quantity"])
                key = (invoice_line_id, item["tax_id"])
                held = unrowed.get(key, (Decimal(0), Decimal(0)))
                unrowed[key] = (held[0] + quantize(item["base"] * share, ctx.currency),
                                held[1] + quantize(item["amount"] * share, ctx.currency))
    taken_qty: dict[str, Decimal] = {}
    taken_money: dict[str, Decimal] = {}
    taken_base: dict[tuple[str, str], Decimal] = {}
    taken_tax: dict[tuple[str, str], Decimal] = {}
    included = _price_included(ctx, sorted({item["tax_id"] for items in per_line.values() for item in items}))
    out = []
    for _, ln, qty, amount in picked:
        if ln["item_id"] is None:  # by amount: the part of the line's net that went back, with this share
            net = (nets or {}).get(ln["id"], to_decimal(ln["amount"]))
            before_a = so_far[ln["id"]][1] + taken_money.get(ln["id"], Decimal(0))
            taken_money[ln["id"]] = before_a + amount
            part, whole = before_a + amount, net
        else:
            before_q = so_far[ln["id"]][0] + taken_qty.get(ln["id"], Decimal(0))
            taken_qty[ln["id"]] = before_q + qty
            part, whole = before_q + qty, to_decimal(ln["quantity"])
        slot: list = []
        for item in per_line.get(ln["line_no"] if ln["line_no"] is not None else -1, []):
            key = (ln["id"], item["tax_id"])
            own_base, own_tax = unrowed.get(key, (Decimal(0), Decimal(0)))
            base = quantize(item["base"] * part / whole, ctx.currency) - (
                credited_base.get(key, Decimal(0)) + taken_base.get(key, Decimal(0)) + own_base)
            tax = quantize(item["amount"] * part / whole, ctx.currency) - (
                credited_tax.get(key, Decimal(0)) + taken_tax.get(key, Decimal(0)) + own_tax)
            slot.append({"tax_id": item["tax_id"], "name": item["name"], "base": base, "amount": tax})
        slot.sort(key=lambda item: item["name"])
        # the taxes inside this credit line, which its income leg leaves out, are never more than the line
        excess = sum((item["amount"] for item in slot if included.get(item["tax_id"])), Decimal(0)) - amount
        for item in reversed(slot):
            if excess <= 0:
                break
            if included.get(item["tax_id"]) and item["amount"] > 0:
                cut = min(excess, item["amount"])
                item["amount"] -= cut
                excess -= cut
        for item in slot:
            key = (ln["id"], item["tax_id"])
            taken_base[key] = taken_base.get(key, Decimal(0)) + item["base"]
            taken_tax[key] = taken_tax.get(key, Decimal(0)) + item["amount"]
        out.append(TaxedLine(sum((item["base"] for item in slot[:1]), Decimal(0)), slot))
    by_tax = _by_tax(out)
    total = sum((item["amount"] for item in by_tax), Decimal(0))
    shown = _by_tax(out, keep_zero=True)
    if not by_tax and not tax_on(ctx):
        # nothing to take off, and the tax rows could not be stored with the Tax app switched off
        return _no_credit_tax(picked)
    # a price-included tax is already inside the credited line's amount: it is taken out of the sales figure,
    # never added on top of it
    inside = [sum((item["amount"] for item in slot.taxes if included.get(item["tax_id"])), Decimal(0))
              for slot in out]
    return CreditTax(out, by_tax, total, sorted(r["id"] for r in stored), sorted({i["tax_id"] for i in shown}),
                     inside, total - sum(inside, Decimal(0)), shown)


def next_credit_note_number(ctx: Ctx, posting_date: date) -> str:
    """The next number of the shared credit-note series (taxed and untaxed credits are one series).
    The only caller of next_number with "CN"."""
    return next_number(ctx, "CN", posting_date)


def credit_taxed(ctx: Ctx, plan, operation_key: str | None) -> dict:
    """A taxed credit note's commit: the stock returns, the mirror posting and the invoice's outstanding.

    It writes what `stock_sales.credit` writes (the credit note, its lines, one return per issue, the
    outstanding conditional on the read) but posts the mirror of a taxed invoice — sales debit for the
    untaxed credit, one liability debit per tax, receivable credit for the whole — then stores the
    negated link and report rows. The stock returns go through the shared `stock_sales.return_part`
    call, as the untaxed commit's do; only the mirror posting and the stored tax rows live here."""
    from . import stock_sales as ss

    inv = plan.invoice
    number = next_credit_note_number(ctx, plan.when)
    ledger.lock_chain(ctx)
    cid = new_id()
    ctx.conn.execute(t.credit_note.insert().values(
        id=cid, company_id=ctx.company_id, number=number, invoice_id=inv["id"], customer_id=inv["customer_id"],
        posting_date=plan.when, currency=ctx.currency, total=plan.total, operation_key=operation_key,
        created_at=now()))
    stock_lines: list[ledger.Line] = []
    stored: list[tuple[int, str, object]] = []
    for k, cl in enumerate(plan.lines, 1):
        lid = new_id()
        ctx.conn.execute(t.credit_note_line.insert().values(**ss.credit_line_values(ctx, cid, lid, k, cl)))
        slot = plan.line_taxes[k - 1] if getattr(plan, "line_taxes", None) else None
        stored.append((k, lid, slot))
        for p in cl.parts:
            out = ss.return_part(ctx, "sales_credit_note", cid, plan.when, p)
            stock_lines += ss.lines_of(out["ledger_lines"])
            ctx.conn.execute(t.credit_note_return.insert().values(
                id=new_id(), company_id=ctx.company_id, credit_note_line_id=lid, currency=ctx.currency,
                original_voucher_type=p.voucher_type, original_voucher_id=p.voucher_id, original_line=p.stock_line,
                warehouse_id=p.warehouse, quantity=p.qty, cost=to_decimal(out["cost"]),
                stock_entry_id=out["entry_id"]))
    lines = [*ss.returns_legs(ctx, plan, plan.untaxed),
             *credit_tax_lines(ctx, plan.by_tax),
             ledger.Line(ledger.account_by_number(ctx, AR)["id"], credit=plan.total,
                         party_id=plan.customer["id"]),
             *ss.summed(stock_lines)]
    ledger.post(ctx, plan.when, "sales_credit_note", cid, lines)
    store_tax_lines(ctx, "sales_credit_note", cid, plan.when, "sales_credit_note_line",
                    [(k, lid, slot) for k, lid, slot in stored if slot is not None and slot.taxes], "out", sign=-1)
    res = ctx.conn.execute(t.invoice.update().where(
        t.invoice.c.id == inv["id"], t.invoice.c.outstanding == inv["outstanding"],
        t.invoice.c.functional_outstanding == inv["functional_outstanding"]).values(
        outstanding=plan.outstanding,
        functional_outstanding=to_decimal(inv["functional_outstanding"]) - plan.total,
        status=plan.status))
    if res.rowcount != 1:
        raise Refusal("That invoice changed while the credit note was being saved; nothing was saved.", "conflict")
    audit(ctx, "create_credit_note", "sales_credit_note", cid, detail={"number": number, "total": str(plan.total),
                                                                      "invoice": inv["number"]})
    return {"id": cid, "number": number}


def invoice_email(customer: dict, number: str, priced: list[PricedLine], total: Decimal, due: date,
                  ctx: Ctx, *, shown: Shown | None = None, currency: str | None = None) -> tuple[str, str]:
    """One text builder for the card's template and the allocated invoice's message.

    Record logical lines while building them, so newlines in customer/item data
    cannot shift the card's money records onto a different line.

    Every figure is in the invoice's `currency` (the books currency when not
    given), at that currency's scale, and the total names it. A card
    records a figure as its amount only when the card's currency is the
    invoice's: a foreign figure is shown, never recorded as books money.
    """
    ccy = currency or ctx.currency
    record = shown if shown is not None and shown.currency == ccy else None
    subject = f"Invoice {number} from {ctx.company_name}"
    if shown is not None:
        shown.line("Email subject", subject)
    body_lines = []

    def line(value: str) -> None:
        body_lines.append(value)
        if shown is not None:
            shown.line("Email body", value)

    for value in (f"Hello {customer['name']},", "", f"Please find invoice {number} below.", ""):
        line(value)
    for p in priced:
        rate = record.unit_price(p.rate) if record is not None else fmt_rate(p.rate, ccy)
        amount = record.amount(p.amount) if record is not None else fmt(p.amount, ccy)
        name = p.item["name"] if p.item is not None else (p.text or "")
        line(f"  {fmt_qty(p.quantity)} x {name} @ {rate} = {amount}")
    line("")
    total_text = record.amount(total) if record is not None else fmt(total, ccy)
    for value in (f"Total: {total_text} {ccy}", f"Due: {due:%d %b %Y}", "",
                  f"Thank you, {ctx.company_name}"):
        line(value)
    return subject, "\n".join(body_lines)


def item_tax_row_ids(ctx: Ctx, item_ids: list[str]) -> list[tuple[str, str]]:
    """The rows that hold the tax of these items and the normal tax of the books, for the read set of a card that
    chooses the tax of its lines: the card ends when one changes. None when the tax app is off."""
    try:
        rows = call_service(ctx, "sales", "tax.item_rows", {"item_ids": sorted(set(item_ids))})["ids"]
    except Refusal as exc:
        if exc.code == "plugin_not_enabled":
            return []
        raise
    return [("tax_item", row) for row in rows]


def _zero(ctx: Ctx) -> Decimal:
    return quantize(Decimal(0), ctx.currency)  # zero at the currency's scale: 0.00, 0 for JPY


def create_invoice(ctx: Ctx, customer: dict, lines: list[tuple[dict | None, Decimal]], posting_date: date,
                   submit: bool = True, email: bool = False, operation_key: str | None = None,
                   warehouses: list[str | None] | None = None, order: dict | None = None, *,
                   sender: outbox.SenderSnapshot | None = None,
                   email_check: Callable[[], None] | None = None,
                   rates: list[Decimal | None] | None = None,
                   discount_percent: Decimal | None = None, discount_amount=None,
                   line_taxes: list[list[str]] | None = None,
                   currency: str | None = None, rate_spelling: str | None = None,
                   recurring_run_id: str | None = None,
                   tags: list[dict | None] | None = None,
                   line_accounts: list[dict | None] | None = None,
                   due: date | None = None,
                   opening: dict | None = None,
                   made_by: str | None = None,
                   stock_fields: list[dict] | None = None,
                   deductions: list[Deduction] | None = None,
                   outside_order_id: str | None = None,
                   tax_facts: TaxFacts | None = None) -> dict:
    """Save the invoice as a draft with its lines, then, unless a draft was asked for, submit it in the
    same transaction (the database admits lines only into a draft). A stock line keeps the id of the warehouse the
    owner named, if any (`warehouses`: resolved ids, never the owner's words). From an order, the lines are what its deliveries hold uninvoiced, worked out under the order's
    lock (the number, the chain head, then the order: the engine's one lock order), each covering its deliveries.
    From an order with a discount the invoice takes its share of that discount and states none of its own.
    A creation discount (`discount_percent` or `discount_amount`, never both) is taken off the lines' net; the
    stored total is the reduced total, and the lines keep their net amounts. `line_taxes` names each line's taxes
    in line order (from an order, the order of the lines its deliveries make): the taxable base of a line is its net less its discount share,
    the stored total is the compute's total, and the link and report rows are stored after the posting (for a
    draft, at its creation). A foreign invoice (`currency`, with its resolved `rate_spelling`) prices, discounts
    and taxes in its own money and stores its rate with its converted books figures. `tags` carries each line's
    tags in line order (a kind name to value name mapping, or nothing when the line is untagged): each tagged
    line's set is stored with the line, and its sales leg carries the tags. An invoice from an order takes no
    tags: its lines come from the order's deliveries. A line with no item is `(None, amount)` with its entry in
    `line_accounts`, in line order (None for an item line; an order's lines take none): `{"account": row,
    "note": text or None}`, written with a null item, quantity 1, rate and amount the amount, a null kind and
    its text in the note; its credit posts to its own account. A sent `due` date wins over every rule. `opening`
    (`{"original_date": date, "old_number": str}`) marks an opening invoice and stores both. `made_by` names the
    plugin that made the invoice; its audit row is `make_invoice` with the maker in its detail instead of
    `submit_invoice`. `stock_fields` is, in line order, the lot, serial, expired-lot tick and reservation each line
    named (as `stock_sales.named_fields` gives them; an order's lines take none): the submission issues each line
    with them, as its card showed: the named serial, from the named lot, through the named reservation.
    `deductions` are the lines that take standing deposits off (a quote's conversion), after the goods lines:
    each a `Deduction`, written with its account, note and deposit invoice, its amount below zero, its tax the
    deposit's stored rows negated (never computed again). A discount spreads over the goods lines only.
    `outside_order_id` is the id of the order another program took outside the books, stored with the invoice
    (the caller refuses a repeat first; the table's unique key is the backstop). `tax_facts` hands on, for each
    line, that its words were "no tax" and where its price came from, so that the tax app chooses the tax of each
    line as the card showed it; the answer then carries the words of the choice (`tax_notes`)."""
    from . import stock_sales as ss
    from . import discounts as discounts

    inv_ccy = currency or ctx.currency
    home = inv_ccy == ctx.currency
    number = next_number(ctx, "INV", posting_date)
    cover = None
    if order is not None:
        ledger.lock_chain(ctx)
        cover = ss.plan_order_invoice(ctx, ss.lock_order(ctx, order["id"]))
        lines = [(b.item, b.qty) for b in cover.lines]
        priced, net = price_lines(ctx, lines, [b.order_line["rate"] for b in cover.lines], inv_ccy)
        stored_percent, stored_amount, total = ss.order_invoice_discount(
            ctx, cover.order, discount_percent, discount_amount, net)
    else:
        priced, net = price_lines(ctx, lines, rates, inv_ccy, line_accounts=line_accounts,
                                  customer_id=customer["id"] if home else None)
        if home:
            stored_percent, stored_amount, total = discounts.creation_discount(ctx, net, discount_percent,
                                                                               discount_amount)
        else:
            stored_percent, stored_amount, total = creation_discount_ccy(ctx, net, discount_percent, discount_amount,
                                                                         inv_ccy)
    # an order's lines are worked out again here, under its lock: no name may fall off them
    assert cover is None or line_taxes is None or len(line_taxes) == len(priced)
    names = [_clean_names(line_taxes[n] if line_taxes is not None and n < len(line_taxes) else [])
             for n in range(len(priced))]
    discounted = [p.amount - share for p, share in zip(
        priced, split_discount(ctx, [p.amount for p in priced], stored_amount or Decimal(0), inv_ccy))]
    tax = plan_invoice_tax(ctx, customer["id"], priced, posting_date, discounted, names, inv_ccy, tax_facts)
    deducted = list(deductions or [])
    if deducted:
        assert cover is None and home, "a deduction is a home invoice's own line"
        goods_total = tax.total if tax.by_tax else total
        tax = merge_deductions(ctx, tax, discounted, goods_total, deducted)
        priced = priced + price_lines(ctx, [], currency=inv_ccy, deductions=deducted)[0]
        total = tax.total
    elif tax.by_tax:
        total = tax.total
    rate_value = None if home or rate_spelling is None else to_decimal(rate_spelling)
    functional_total = total if home else convert_to_books(ctx, total, inv_ccy, rate_spelling or "")
    inv_id = new_id()
    if due is None:
        due = invoice_due_date(customer, posting_date)
    _invoice_values = dict(
        id=inv_id, company_id=ctx.company_id, number=number, customer_id=customer["id"],
        posting_date=posting_date, due_date=due, currency=inv_ccy, total=total,
        outstanding=quantize(Decimal(0), inv_ccy), rate=rate_value, functional_currency=ctx.currency,
        functional_total=functional_total, functional_outstanding=_zero(ctx),
        discount_percent=stored_percent, discount_amount=stored_amount,
        status="draft", operation_key=operation_key, created_at=now(),
        opening=opening is not None, original_date=(opening or {}).get("original_date"),
        old_number=(opening or {}).get("old_number"), made_by=made_by, outside_order_id=outside_order_id)
    if "recurring_run_id" in t.invoice.c:
        _invoice_values["recurring_run_id"] = recurring_run_id
    ctx.conn.execute(t.invoice.insert().values(**_invoice_values))
    # a line's kind is what it was sold as: the item's kind now, or, for a line billing an order's deliveries, the
    # kind they were delivered as (an item delivered as a service and made a stock item since moved no stock)
    kinds = [(p.item["kind"] if p.item is not None else None) for p in priced] if cover is None else [
        b.kind for b in cover.lines]
    tag_list = None if cover is not None else tags
    if tag_list is not None and deducted:
        tag_list = [*tag_list, *([None] * len(deducted))]
    if tag_list is not None:
        assert len(tag_list) == len(priced)
    goods = len(priced) - len(deducted)
    line_ids = []
    for n, p in enumerate(priced):
        line_ids.append(new_id())
        set_id = dimensions.set_for(ctx, tag_list[n]) if tag_list is not None else None
        if n >= goods:
            d = deducted[n - goods]
            ctx.conn.execute(t.invoice_line.insert().values(
                id=line_ids[-1], company_id=ctx.company_id, invoice_id=inv_id, currency=inv_ccy,
                item_id=None, account_id=d.account["id"], quantity=p.quantity, rate=p.rate,
                amount=p.amount, line_no=n + 1, named_warehouse_id=None, item_kind=None, note=p.text,
                dimension_set_id=None, deposit_invoice_id=d.deposit_invoice_id))
            continue
        if p.item is None:
            entry = line_accounts[n]
            ctx.conn.execute(t.invoice_line.insert().values(
                id=line_ids[-1], company_id=ctx.company_id, invoice_id=inv_id, currency=inv_ccy,
                item_id=None, account_id=entry["account"]["id"], quantity=p.quantity, rate=p.rate,
                amount=p.amount, line_no=n + 1, named_warehouse_id=None, item_kind=None, note=p.text,
                dimension_set_id=set_id))
            continue
        ctx.conn.execute(t.invoice_line.insert().values(
            id=line_ids[-1], company_id=ctx.company_id, invoice_id=inv_id, currency=inv_ccy,
            item_id=p.item["id"], quantity=p.quantity, rate=p.rate, amount=p.amount, line_no=n + 1,
            named_warehouse_id=(warehouses or [None] * len(priced))[n], item_kind=kinds[n],
            dimension_set_id=set_id))
    if cover is not None:
        ss.record_order_cover(ctx, cover, line_ids)
    if submit:
        named = {} if stock_fields is None else {
            lid: fields for lid, fields in zip(line_ids, stock_fields, strict=True) if fields}
        submit_draft(ctx, inv_id, None, audited=False, invoice_tax=tax if has_tax_rows(tax) else None,
                     line_fields=named)
    elif has_tax_rows(tax):
        store_tax_lines(ctx, "sales_invoice", inv_id, posting_date, "sales_invoice_line",
                        [(n, lid, tax.by_no[n]) for n, lid in enumerate(line_ids, 1)], "out",
                        currency=inv_ccy)
    if cover is not None:
        ss.set_order_status(ctx, cover.order)
    queued_to = None
    # A draft is never emailed, whatever the caller asked: submit it, then email it.
    if email and submit:
        subject, body = invoice_email(customer, number, priced, total, due, ctx, currency=inv_ccy)
    # Run on both send paths, after invoice writes and immediately before queueing.
    # A changed approval rolls these writes and the allocated number back too.
    if email_check is not None:
        email_check()
    if email and submit:
        outbox.enqueue(ctx, "send_message", customer["email"], subject, body, operation_key,
                       sender=sender, attachments=())
        queued_to = customer["email"]
    detail = {"number": number, "total": str(total)}
    if made_by:
        detail["made_by"] = made_by
    audit(ctx, "make_invoice" if made_by else ("submit_invoice" if submit else "save_draft_invoice"),
          "sales_invoice", inv_id, detail=detail)
    return {"id": inv_id, "number": number, "total": total, "due": due, "submitted": submit,
            "email_to": queued_to, "currency": inv_ccy,
            "rate": None if home else rate_spelling, "functional_total": functional_total,
            "tax_notes": tax.notes}


def invoice_lines(ctx: Ctx, inv_id: str) -> list[dict]:
    """An invoice's lines in their order on it (older lines, which have no number, by id)."""
    return [dict(r) for r in ctx.conn.execute(select(t.invoice_line).where(
        t.invoice_line.c.company_id == ctx.company_id, t.invoice_line.c.invoice_id == inv_id
    ).order_by(t.invoice_line.c.line_no.asc().nulls_last(), t.invoice_line.c.id)).mappings()]


def check_draft(ctx: Ctx, inv: dict, invoice_tax: InvoiceTax | None = None) -> list[dict]:
    """The refusals before a draft is submitted; returns its lines. With tax (`invoice_tax`: the computed plan
    on the create-and-submit path, the stored rows on a later submit), the lines less the discount plus the
    added tax add to the stored total; without it the lines add to the net, not to the stored (reduced) total."""
    if inv["company_id"] != ctx.company_id:
        raise Refusal("That invoice belongs to another company.", "invoice_unknown")
    if inv["status"] != "draft":
        raise Refusal(f"{inv['number']} is not a draft (it is {inv['status']}), so it can't be submitted.",
                      "not_a_draft")
    ledger.open_period(ctx, inv["posting_date"])
    lines = invoice_lines(ctx, inv["id"])
    net = sum((ln["amount"] for ln in lines), Decimal(0))
    added = invoice_tax.excluded if invoice_tax is not None and invoice_tax.by_tax else Decimal(0)
    if not lines or net - (inv["discount_amount"] or Decimal(0)) + added != inv["total"]:
        raise Refusal(f"{inv['number']}'s lines do not add up to its total, so it can't be submitted.",
                      "lines_differ")
    return lines


def sale_leg_bases(discounted: list[Decimal], by_no: dict | None,
                   numbers: list[int]) -> list[Decimal] | None:
    """Each foreign sales leg's credit, in line order: the line's tax base when the invoice carries tax
    (a line without tax keeps its discounted net), else None, meaning the legs credit the discounted nets.
    `numbers` are the lines' numbers on the invoice, matching `by_no`'s keys."""
    if not by_no:
        return None
    return [by_no[no].base if no in by_no else net for net, no in zip(discounted, numbers)]


def sale_legs(figure, bases: list, tags: list, accounts: list, sales_id: str,
              deductions: list | None = None) -> list:
    """Home sales legs as (account id, credit, tags), grouped by (account, tag set) in first-appearance
    order: with one group the figure itself, so one group posts today's credit byte for byte; otherwise
    each group's bases summed, with the last leg taking the difference when the bases' sum differs from
    the figure by the tax rounding. The posting and the card's books rows share these legs. A deduction line
    (`deductions`, in line order: True for a line taking a deposit off) keeps a leg of its own, never grouped
    with a goods line, and the difference never lands on it."""
    assert len(bases) == len(tags) == len(accounts)
    flags = list(deductions) if deductions is not None else [False] * len(bases)
    assert len(flags) == len(bases)
    aids = [aid or sales_id for aid in accounts]
    maps = [mapping or None for mapping in tags]
    keys = [(aid, tuple(sorted(m.items())) if m else ()) + (("deduction",) if flag else ())
            for aid, m, flag in zip(aids, maps, flags)]
    order: list = []
    sums: dict = {}
    firsts: dict = {}
    for n, (base, key) in enumerate(zip(bases, keys)):
        if key not in sums:
            order.append(key)
            sums[key] = Decimal(0)
            firsts[key] = n
        sums[key] += to_decimal(base)
    if len(order) == 1:
        n = firsts[order[0]]
        return [(aids[n], to_decimal(figure), maps[n])]
    diff = to_decimal(figure) - sum(sums.values(), Decimal(0))
    goods = [k for k, key in enumerate(order) if not flags[firsts[key]]]
    rest = goods[-1] if goods else len(order) - 1
    out = []
    for k, key in enumerate(order):
        n = firsts[key]
        out.append((aids[n], sums[key] + (diff if k == rest else Decimal(0)), maps[n]))
    return out


def invoice_posting_lines(ctx: Ctx, customer_id: str, total, untaxed=None, taxes: list | None = None, *,
                          currency: str | None = None, rate: Decimal | None = None,
                          rate_spelling: str | None = None, lines: list | None = None,
                          sale_bases: list | None = None, line_bases: list | None = None,
                          line_tags: list | None = None, line_accounts: list | None = None,
                          line_deductions: list | None = None) -> list:
    """The invoice's posting: receivable (the customer as party) for the total against sales for the untaxed
    base, with one credit per tax to its liability account. The submit, its preview and the create-and-submit
    preview use these same lines. Without tax it is the two-line posting, byte for byte.

    Only a line's own sales leg carries its tags: the receivable, the tax lines and the exchange remainder
    never do. At home the sales credits group by (account, tag set) in first-appearance order, each leg the
    sum of its lines' bases (`line_bases`: each line's tax base when the invoice carries tax, else its net
    less its discount share); one group keeps today's figure. Each line credits its own account
    (`line_accounts`, in line order; nothing means the sales account) with its own tags (`line_tags`, in
    line order; nothing means untagged). The three arrive together, or not at all. `line_deductions` marks, in
    line order, the lines that take a deposit off: each keeps its own leg, and a leg below zero posts as a
    debit of its size on its account.

    A foreign invoice converts each line at the invoice rate and keeps the foreign amount on the line: the
    receivable debit of the foreign total, one sales credit per line (`sale_bases`: each line's tax base in
    the invoice currency, in order; the discounted nets when no tax) and one credit per tax, each with its
    converted books figure, plus one home-currency line on the realised exchange account when the converted
    credits and debit differ by a rounding remainder."""
    per_line = line_bases is not None or line_tags is not None or line_accounts is not None
    if per_line:
        assert line_bases is not None and line_tags is not None and line_accounts is not None
        assert len(line_bases) == len(line_tags) == len(line_accounts)
    inv_ccy = currency or ctx.currency
    if inv_ccy == ctx.currency:
        sales = total if untaxed is None else untaxed
        if not per_line:
            return [ledger.Line(ledger.account_by_number(ctx, AR)["id"], debit=total, party_id=customer_id),
                    ledger.Line(ledger.account_by_number(ctx, SALES)["id"], credit=sales),
                    *output_tax_lines(ctx, taxes or [])]
        sales_id = ledger.account_by_number(ctx, SALES)["id"]
        legs = sale_legs(sales, line_bases, line_tags, line_accounts, sales_id, line_deductions)
        return [ledger.Line(ledger.account_by_number(ctx, AR)["id"], debit=total, party_id=customer_id),
                *[ledger.Line(aid, credit=amount, dimensions=mapping) if amount >= 0
                  else ledger.Line(aid, debit=-amount, dimensions=mapping) for aid, amount, mapping in legs],
                *output_tax_lines(ctx, taxes or [])]
    assert rate is not None and rate_spelling is not None and lines is not None
    credits = line_bases if line_bases is not None else (
        sale_bases if sale_bases is not None else lines)
    zero = quantize(Decimal(0), ctx.currency)
    sales_id = ledger.account_by_number(ctx, SALES)["id"]
    line_functionals = [convert_to_books(ctx, amt, inv_ccy, rate_spelling) for amt in credits]
    tax_list = taxes or []
    tax_functionals = [convert_to_books(ctx, item["amount"], inv_ccy, rate_spelling) for item in tax_list]
    functional_total = convert_to_books(ctx, to_decimal(total), inv_ccy, rate_spelling)
    posting = [ledger.Line(ledger.account_by_number(ctx, AR)["id"], debit=to_decimal(total),
                           party_id=customer_id, currency=inv_ccy, rate=rate,
                           functional_debit=functional_total, functional_credit=zero)]
    if not per_line:
        posting += [ledger.Line(sales_id, credit=amt, currency=inv_ccy, rate=rate,
                                functional_debit=zero, functional_credit=func)
                    for amt, func in zip(credits, line_functionals)]
    else:
        aids = [aid or sales_id for aid in line_accounts]
        maps = [mapping or None for mapping in line_tags]
        posting += [ledger.Line(aid, credit=amt, currency=inv_ccy, rate=rate,
                                functional_debit=zero, functional_credit=func, dimensions=mapping)
                    for aid, amt, func, mapping in zip(aids, credits, line_functionals, maps)]
    posting += output_tax_lines(ctx, tax_list, currency=inv_ccy, rate=rate, functionals=tax_functionals)
    remainder = sum(line_functionals, Decimal(0)) + sum(tax_functionals, Decimal(0)) - functional_total
    if remainder != 0:
        exchange = ledger.account_by_type(ctx, "exchange_gain_loss_realised")
        if remainder > 0:
            posting.append(ledger.Line(exchange["id"], debit=remainder))
        else:
            posting.append(ledger.Line(exchange["id"], credit=-remainder))
    return posting


def submit_draft(ctx: Ctx, inv_id: str, operation_key: str | None, *, audited: bool = True,
                 invoice_tax: InvoiceTax | None = None, line_fields: dict[str, dict] | None = None) -> dict:
    """Submit a draft, in the caller's transaction and under the chain-head lock: lock and re-read the draft
    and its lines, issue its stock lines (from the warehouse named, or the one chosen now, recorded in
    sales_invoice_issue), post it with their cost, then set it submitted with its outstanding, refused if the row
    changed. `invoice_tax` is the computed plan on the create-and-submit path (its link and report rows are
    stored after the posting); a later submit reads the stored rows and never recomputes. Each sales leg
    carries its stored line's tags, read back from the line's set, and a line with no item credits its own
    stored account. `line_fields` holds, by line id, the lot, serial, expired-lot tick and reservation each line
    named, which its issue carries (the create-and-submit path only: a stored draft keeps none)."""
    from . import stock_sales as ss

    ledger.lock_chain(ctx)  # the ledger's lock order: the chain head first
    inv = ctx.conn.execute(ledger.for_update(ctx, select(t.invoice).where(
        t.invoice.c.company_id == ctx.company_id, t.invoice.c.id == inv_id))).mappings().first()
    if inv is None:
        raise Refusal("That invoice does not exist in this company.", "invoice_unknown")
    inv = dict(inv)
    if invoice_tax is None:
        invoice_tax = read_stored_tax(ctx, "sales_invoice", inv["id"], inv["total"])
    lines = check_draft(ctx, inv, invoice_tax)
    stock = ss.issue(ctx, "sales_invoice", inv["id"], inv["posting_date"],
                     ss.draft_issues(ctx, lines, line_fields))
    untaxed = invoice_tax.untaxed if invoice_tax is not None and invoice_tax.by_tax else None
    taxes = invoice_tax.by_tax if invoice_tax is not None else None
    inv_ccy = inv["currency"] or ctx.currency
    # each stored line's tags, as the posting line takes them; the create-and-submit path and a later
    # submit take this one way
    named = dimensions.names_of(ctx, [ln["dimension_set_id"] for ln in lines])
    stored_tags = [named[ln["dimension_set_id"]] if ln["dimension_set_id"] else None for ln in lines]
    # a deduction line (a deposit taken off) never takes a share of the discount
    deduction_flags = [ln.get("deposit_invoice_id") is not None for ln in lines]
    discounted = [ln["amount"] - share for ln, share in zip(
        lines, line_discounts(ctx, [ln["amount"] for ln in lines], deduction_flags,
                              inv["discount_amount"] or Decimal(0), inv_ccy))]
    numbers = [ln["line_no"] if ln["line_no"] is not None else pos
               for pos, ln in enumerate(lines, 1)]
    taxed_by_no = invoice_tax.by_no if invoice_tax is not None and invoice_tax.by_tax else None
    bases = sale_leg_bases(discounted, taxed_by_no, numbers) or discounted
    stored_accounts = [ln.get("account_id") for ln in lines]
    if inv_ccy == ctx.currency:
        posting_lines = invoice_posting_lines(ctx, inv["customer_id"], inv["total"], untaxed, taxes,
                                              line_bases=bases, line_tags=stored_tags,
                                              line_accounts=stored_accounts,
                                              line_deductions=deduction_flags)
    else:
        # the draft's stored rate is the rate: never re-resolved, even after the day rate changed
        spelling = format(to_decimal(inv["rate"]), "f")
        posting_lines = invoice_posting_lines(ctx, inv["customer_id"], inv["total"], untaxed, taxes,
                                              currency=inv_ccy, rate=to_decimal(inv["rate"]),
                                              rate_spelling=spelling, lines=discounted,
                                              sale_bases=sale_leg_bases(discounted, taxed_by_no, numbers),
                                              line_bases=bases, line_tags=stored_tags,
                                              line_accounts=stored_accounts)
    posted = ledger.post(ctx, inv["posting_date"], "sales_invoice", inv["id"], posting_lines + stock.lines)
    ss.record_issues(ctx, stock)
    if has_tax_rows(invoice_tax) and not invoice_tax.stored_ids:
        store_tax_lines(ctx, "sales_invoice", inv["id"], inv["posting_date"], "sales_invoice_line",
                        [(n, ln["id"], invoice_tax.by_no[n]) for n, ln in enumerate(lines, 1)], "out",
                        currency=inv_ccy)
    res = ctx.conn.execute(t.invoice.update().where(
        t.invoice.c.id == inv["id"], t.invoice.c.status == "draft", t.invoice.c.total == inv["total"]).values(
        status="submitted", outstanding=inv["total"], functional_outstanding=inv["functional_total"],
        submit_operation_key=operation_key))
    if res.rowcount != 1:
        raise Refusal("That invoice changed while it was being submitted; try again.", "conflict")
    if audited:
        audit(ctx, "submit_invoice", "sales_invoice", inv["id"], detail={"number": inv["number"],
                                                                          "total": str(inv["total"])})
    return {**inv, "status": "submitted", "outstanding": inv["total"],
            "functional_outstanding": inv["functional_total"], "posting": posted}


def open_invoices(ctx: Ctx, customer_id: str) -> list[dict]:
    return [dict(r) for r in ctx.conn.execute(select(t.invoice).where(
        t.invoice.c.company_id == ctx.company_id, t.invoice.c.customer_id == customer_id,
        t.invoice.c.status.in_(("submitted", "partly_paid")),
    ).order_by(t.invoice.c.posting_date, t.invoice.c.number)).mappings()]


def opening_dependencies(ctx: Ctx, item: dict, receivable: dict) -> set[tuple[str, str]]:
    """Verify the stored control line and standing shares before settling an item."""
    posting = ctx.conn.execute(select(m.posting).where(m.posting.c.company_id == ctx.company_id,
        m.posting.c.id == item["posting_id"])).mappings().first()
    line = ctx.conn.execute(select(m.ledger_entry).where(m.ledger_entry.c.company_id == ctx.company_id,
        m.ledger_entry.c.posting_id == item["posting_id"],
        m.ledger_entry.c.line_no == item["control_line_no"])).mappings().first()
    if (posting is None or line is None or posting["voucher_type"] != "opening"
        or posting["voucher_id"] != item["source_voucher_id"] or posting["memo"] != item["source_number"]
        or posting["posting_date"] != item["posting_date"] or line["account_id"] != receivable["id"]
        or line["party_id"] != item["customer_id"] or line["currency"] != item["currency"]
        or line["debit"] != item["amount"] or line["credit"] != 0):
        raise Refusal("The stored opening balance does not match its ledger line.", "payment_source")
    dependencies = {("customer_opening_receivable", item["id"]), ("posting", posting["id"]),
                    ("ledger_entry", line["id"])}
    rows = ctx.conn.execute(select(t.opening_allocation, t.payment.c.status.label("payment_status"),
        t.payment.c.customer_id.label("payment_customer"), t.payment.c.posting_date.label("payment_date"))
        .join(t.payment, (t.payment.c.company_id == t.opening_allocation.c.company_id)
              & (t.payment.c.id == t.opening_allocation.c.payment_id))
        .where(t.opening_allocation.c.company_id == ctx.company_id,
               t.opening_allocation.c.receivable_id == item["id"])).mappings().all()
    live = Decimal(0)
    for row in rows:
        if (row["currency"] != item["currency"] or row["payment_customer"] != item["customer_id"]
                or row["payment_date"] < item["posting_date"] or row["payment_status"] not in ("submitted", "cancelled")):
            raise Refusal("A stored allocation does not match its opening balance.", "payment_source")
        if row["payment_status"] == "submitted":
            live += to_decimal(row["amount"])
        dependencies.update({("customer_opening_allocation", row["id"]), ("sales_payment", row["payment_id"])})
    if to_decimal(item["amount"]) - live != to_decimal(item["outstanding"]):
        raise Refusal("The opening balance does not match its standing receipts.", "payment_source")
    return dependencies


DUPLICATE_DAYS = 7  # a payment of the same amount this close is flagged as a possible duplicate


@dataclass
class PaymentPlan:
    """Everything a payment will write, worked out once from the books: the card shows it, the read set names its
    rows, and the commit writes exactly it (recomputed under the commit's locks, so a change refuses or supersedes)."""
    customer: dict
    amount: Decimal
    received: date
    bank: dict
    receivable: dict
    allocations: list[tuple[dict, Decimal]]  # (open invoice as read, amount applied)
    opening_allocations: list[tuple[dict, Decimal]]
    opening_read_set: set[tuple[str, str]]
    unallocated: Decimal
    skipped: list[dict]                      # open invoices dated after the payment, left out
    skipped_opening: list[dict]
    duplicates: list[dict]                   # the customer's payments that look like this one
    method: str | None
    reference: str | None
    currency: str = ""                       # the payment currency (the books currency when home)
    rate: Decimal | None = None              # r2, units of books for one of the payment's (none when home)
    rate_spelling: str | None = None         # r2 as stored and shown
    rate_date: date | None = None            # the stored rate's first date (none when custom or home)
    custom_rate: bool = False
    functional_amount: Decimal | None = None  # the received total in books money (foreign only)
    exchange: dict | None = None             # 6810 when some allocation's gain is nonzero
    books: str = ""                          # the functional currency
    allocation_bs: list[Decimal] = field(default_factory=list)    # B per allocation, in plan order
    allocation_gains: list[Decimal] = field(default_factory=list)  # g per allocation, in plan order
    other_open: list[dict] = field(default_factory=list)  # open invoices in another currency, dated by the payment

    def posting_lines(self) -> list:
        if self.rate is None:
            return [ledger.Line(self.bank["id"], debit=self.amount),
                    ledger.Line(self.receivable["id"], credit=self.amount, party_id=self.customer["id"])]
        assert self.functional_amount is not None and self.currency and self.books
        zero = quantize(Decimal(0), self.books)
        lines = [ledger.Line(self.bank["id"], debit=self.functional_amount),
                 ledger.Line(self.receivable["id"], credit=self.amount, party_id=self.customer["id"],
                             currency=self.currency, rate=self.rate,
                             functional_debit=zero, functional_credit=self.functional_amount)]
        for gain in self.allocation_gains:
            if gain == 0:
                continue
            assert self.exchange is not None
            if gain > 0:
                lines.append(ledger.Line(self.receivable["id"], debit=gain, party_id=self.customer["id"]))
                lines.append(ledger.Line(self.exchange["id"], credit=gain))
            else:
                lines.append(ledger.Line(self.receivable["id"], credit=-gain, party_id=self.customer["id"]))
                lines.append(ledger.Line(self.exchange["id"], debit=-gain))
        return lines


def _norm_ref(text: str | None) -> str:
    return " ".join((text or "").lower().split())


# A card lists every document it settles. These lines stay free for the company and date lines and for the longer
# head of the card that reverses it.
ONE_CARD_SPARE_LINES = 5


def most_on_one_card(count: int, preview_of) -> int:
    """How many of `count` settled documents, oldest first, one card takes; `preview_of(n)` previews the first n.
    0 when not even one has room: then the documents are not what fills the card."""
    low, high = 0, count - 1
    while low < high:
        middle = (low + high + 1) // 2
        if card_has_room(preview_of(middle).card.as_dict(), ONE_CARD_SPARE_LINES):
            low = middle
        else:
            high = middle - 1
    return low


def payment_amount(ctx: Ctx, value, currency: str | None = None) -> Decimal:
    """More than zero, exact at the payment currency's scale (JPY none, USD two, KWD three places)."""
    from erpclaw_core.money import MoneyError, to_amount
    code = currency or ctx.currency
    try:
        amount = to_amount(value, code)
    except MoneyError as e:
        raise Refusal(f"The amount received must be a plain amount in {code}: {e}.", "bad_amount") from None
    if amount <= 0:
        raise Refusal("The amount received must be more than zero.", "bad_amount")
    return amount


_RATE_SHAPE = re.compile(r"^(0|[1-9][0-9]*)(\.[0-9]{1,8})?$")



# The core's rule for an exchange rate that a person names (the card asks, counts at the stored rate of that day
# too, and warns when the two are far apart) reads the rates a preview took under the first key of the context; the
# core marks the preview it makes again at the stored rates with the second.
NAMED_RATES, AT_STORED_RATES = "named_rates", "named_rates_stored"


def stored_rate(ctx: Ctx, currency: str, day) -> str | None:
    """The rate stored for the currency on that day, or None."""
    try:
        found = call_service(ctx, "sales", "currency.lookup_rate", {"currency": currency, "date": day.isoformat()})
    except Refusal as exc:
        if exc.code == "no_rate":
            return None
        raise
    return found["rate"]


def take_named_rate(ctx: Ctx, currency: str, day, named: str) -> str:
    """The rate an entry takes when a person named one: the named rate, noted for the core's rule; in the preview
    the core makes again at the stored rates, the stored rate of that day."""
    rate = named
    if ctx.extra.get(AT_STORED_RATES):
        rate = stored_rate(ctx, currency, day)
        if rate is None:
            raise Refusal(f"No rate for {currency} is stored for that day.", "no_rate")
    ctx.extra.setdefault(NAMED_RATES, []).append({"currency": currency, "rate": rate})
    return rate


def keep_draft_rate(ctx: Ctx, currency: str, day, rate: str) -> str:
    """The rate a draft's submit takes: the draft's own. A draft rate that is not the rate stored for its day was
    named, so it is taken as a named rate."""
    stored = stored_rate(ctx, currency, day)
    if stored is not None and Decimal(stored) == Decimal(rate):
        return rate
    return take_named_rate(ctx, currency, day, rate)


def _normalize_sent_rate(raw: object) -> str:
    """A sent rate in its stored spelling: Decimal-normalized (no trailing zeros, which the ledger refuses),
    positive, at most 8 places, and a whole part of at most `MAX_INTEGER_DIGITS` digits (rate_too_large)."""
    if isinstance(raw, (float, bool)):
        raise Refusal("A rate is positive with at most 8 decimals.", "bad_rate", field="rate")
    try:
        text = raw.strip() if isinstance(raw, str) else raw
        number = text if isinstance(text, Decimal) else Decimal(text)
    except (InvalidOperation, ValueError, AttributeError, TypeError):
        raise Refusal("A rate is positive with at most 8 decimals.", "bad_rate", field="rate") from None
    if not number.is_finite():
        raise Refusal("A rate is positive with at most 8 decimals.", "bad_rate", field="rate")
    if number != 0 and number.adjusted() >= MAX_INTEGER_DIGITS:
        raise Refusal(f"A rate has at most {MAX_INTEGER_DIGITS} digits before the decimal point.",
                      "rate_too_large", field="rate")
    spelling = format(number.normalize(), "f")
    if not _RATE_SHAPE.match(spelling) or not re.search(r"[1-9]", spelling):
        raise Refusal("A rate is positive with at most 8 decimals.", "bad_rate", field="rate")
    return spelling


def bank_account(ctx: Ctx, said: str | None, *, use_default: bool = False, clearing: bool = False,
                 money_out: bool = False) -> dict:
    """The account the money went into: a named account first, whatever the number of bank accounts; otherwise the
    default when one is marked (only when the caller opts in with `use_default`), else the one bank account;
    several and none named is a question; none at all is refused. With `clearing`, a clearing account is taken
    too when it is named, and when the question comes anyway it is one of the choices, after the bank accounts, by
    number (not a group, not frozen); it is never the default, and with one bank account there is no question.
    With `money_out` the money left the account, and the question says so (it asks where the money came from)."""
    rows = [dict(r) for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id)).mappings()]
    eligible = sorted((a for a in rows if a["account_type"] == "bank" and not a["is_group"] and not a["frozen"]),
                      key=lambda a: a["number"])
    label = [f"{a['number']} {a['name']}" for a in eligible]
    if said:
        from erpclaw_core.masters import normalise_name
        hit = [a for a in rows if a["number"] == said.strip() or normalise_name(a["name"]) == normalise_name(said)
               or normalise_name(f"{a['number']} {a['name']}") == normalise_name(said)]
        if len(hit) == 1:
            a = hit[0]
            if clearing and a["account_type"] == "provider_clearing":
                require_bank_or_clearing(a)
                return a
            if a["is_group"]:
                raise Refusal(f"{a['number']} {a['name']} is a group account.", "account_not_bank")
            if a["account_type"] != "bank":
                raise Refusal(f"{a['number']} {a['name']} is not a bank account.", "account_not_bank")
            if a["frozen"]:
                raise Refusal(f"{a['number']} {a['name']} is frozen.", "account_frozen")
            return a
        raise Refusal(f"I can't find a bank account called '{said}'. "
                      + (f"The bank accounts are: {', '.join(label)}." if label else ""),
                      "account_unknown", options=label, field="account",
                      choices=[{"label": lb, "ref": {"account": a["number"]}} for lb, a in zip(label, eligible)])
    if use_default and eligible:
        from erpclaw_core.bank_default import default_bank_account

        default = default_bank_account(ctx, "sales")
        if default is not None:
            hit = next((a for a in eligible if a["id"] == default["id"]), None)
            if hit is not None:
                return {**hit, "Detail": default["Detail"]}
    if not eligible:
        raise Refusal(f"{ctx.company_name} has no bank account to record it in.", "no_bank_account")
    if len(eligible) > 1:
        if clearing:  # the question names the clearing accounts too: they hold money to come from a provider
            eligible += sorted((a for a in rows if a["account_type"] == "provider_clearing" and not a["is_group"]
                                and not a["frozen"]), key=lambda a: a["number"])
            label = [f"{a['number']} {a['name']}" for a in eligible]
        way = "come from" if money_out else "go into"
        raise Refusal(f"Which account did the money {way}: {', '.join(label)}?", "account_ambiguous", options=label,
                      field="account",
                      choices=[{"label": lb, "ref": {"account": a["number"]}} for lb, a in zip(label, eligible)])
    return eligible[0]


def receivable_account(ctx: Ctx) -> dict:
    rows = [dict(r) for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.account_type == "receivable",
        m.account.c.is_group.is_(False))).mappings()]
    if len(rows) != 1:
        raise Refusal("The chart of accounts needs exactly one receivable account to record a customer payment; "
                      f"it has {len(rows)}.", "receivable_account")
    return rows[0]


def _not_open(inv: dict) -> str:
    return {"paid": f"{inv['number']} is already paid.", "cancelled": f"{inv['number']} is cancelled.",
            "draft": f"{inv['number']} is a draft, so nothing is owed on it yet."}.get(
        inv["status"], f"{inv['number']} is not open.")


def currencies_of(invoices: list[dict], books: str) -> list[str]:
    """The currencies of these invoices, each once, in order of the codes."""
    return sorted({i["currency"] or books for i in invoices})


def say_other_currencies(invoices: list[dict], books: str) -> str:
    return f"Invoices in {' and '.join(currencies_of(invoices, books))} are open too; pay them in a payment of their own."


def plan_payment(ctx: Ctx, customer: dict, amount, received: date, *, invoice: dict | None = None,
                 oldest_first: bool = False, account: str | None = None, method: str | None = None,
                 reference: str | None = None, currency: str | None = None, rate=None,
                 debit_account: dict | None = None, on_account: bool = False) -> PaymentPlan:
    """Which invoices the money goes to, and every refusal and question before a card is made. `debit_account`
    is a checked account row used in place of the bank lookup; `on_account` leaves the whole amount as credit
    with no invoice touched. Both stay off for the cards."""
    sent_currency = currency.strip().upper() if isinstance(currency, str) and currency.strip() else None
    if isinstance(rate, str):
        sent_rate_raw = rate.strip() or None
    else:
        sent_rate_raw = rate
    if invoice is None and (sent_currency is not None or sent_rate_raw is not None):
        raise Refusal("Name the invoice to pay it in another currency.", "foreign_needs_invoice")
    if invoice is not None:
        inv_ccy = invoice["currency"] or ctx.currency
        if sent_currency is not None:
            known = ctx.conn.execute(select(m.currency.c.code).where(
                m.currency.c.code == sent_currency)).first()
            if known is None:
                raise Refusal(f"ERPClaw knows no currency {sent_currency}.", "unknown_currency", field="currency")
            pay_ccy = sent_currency
        else:
            pay_ccy = inv_ccy
        if pay_ccy != inv_ccy:
            raise Refusal(f"Invoice {invoice['number']} is in {inv_ccy}; this payment is in {pay_ccy}.",
                          "currency_mismatch", field="currency")
    else:
        pay_ccy = ctx.currency
    normalized = _normalize_sent_rate(sent_rate_raw) if sent_rate_raw is not None else None
    pay_rate: Decimal | None = None
    rate_spelling: str | None = None
    rate_date: date | None = None
    custom = False
    if pay_ccy == ctx.currency:
        if normalized is not None and Decimal(normalized) != 1:
            raise Refusal(f"The payment is in {ctx.currency}, so its rate is 1.",
                          "same_currency_rate", field="rate")
    elif normalized is not None:
        rate_spelling = take_named_rate(ctx, pay_ccy, received, normalized)
        pay_rate = Decimal(rate_spelling)
        custom = True
    else:
        try:
            found = call_service(ctx, "sales", "currency.lookup_rate",
                                 {"currency": pay_ccy, "date": received.isoformat()})
        except Refusal as exc:
            if exc.code == "no_rate":
                raise Refusal(exc.message, "no_rate", next_action="set_exchange_rate") from None
            raise
        rate_spelling = found["rate"]
        pay_rate = Decimal(rate_spelling)
        rate_date = date.fromisoformat(found["rate_date"])
    amount = payment_amount(ctx, amount, pay_ccy)
    if received > ctx.today:
        raise Refusal("A payment can't be dated in the future.", "future_date")
    bank = (debit_account if debit_account is not None
            else bank_account(ctx, account, use_default=True, clearing=True))
    receivable = receivable_account(ctx)
    opens = open_invoices(ctx, customer["id"])
    # With no invoice named the payment is in the books currency, so an open invoice in another currency is not
    # a target; the card and the question say that these exist.
    other_open = [i for i in opens if i["posting_date"] <= received and (i["currency"] or ctx.currency) != pay_ccy
                  ] if invoice is None and not on_account else []
    opening_items = [dict(r) for r in ctx.conn.execute(select(m.customer_opening_receivable).where(
        m.customer_opening_receivable.c.company_id == ctx.company_id,
        m.customer_opening_receivable.c.customer_id == customer["id"],
        m.customer_opening_receivable.c.status == "open")).mappings()]
    opening_read_set = set()
    if invoice is None and not on_account:
        for item in opening_items:
            if (item["currency"] or ctx.currency) != pay_ccy:
                continue
            opening_read_set.update(opening_dependencies(ctx, item, receivable))
    if invoice is not None:
        if invoice["status"] not in ("submitted", "partly_paid"):
            raise Refusal(_not_open(invoice), "invoice_not_open")
        if invoice["posting_date"] > received:
            raise Refusal(f"A payment received on {received:%d %b %Y} can't settle {invoice['number']}, dated "
                          f"{invoice['posting_date']:%d %b %Y}.", "payment_before_invoice")
        targets, skipped = [invoice], []
    elif on_account:
        targets, skipped = [], []
    else:
        targets = [i for i in opens if i["posting_date"] <= received
                   and (i["currency"] or ctx.currency) == pay_ccy]
        skipped = [i for i in opens if i["posting_date"] > received
                   and (i["currency"] or ctx.currency) == pay_ccy]
        if len(targets) > 1 and not oldest_first and not any(
                i["posting_date"] <= received and (i["currency"] or ctx.currency) == pay_ccy
                for i in opening_items):
            options = [f"{i['number']} ({fmt(i['outstanding'], ctx.currency)} outstanding)" for i in targets]
            where = f" in {pay_ccy}" if other_open else ""
            also = (" " + say_other_currencies(other_open, ctx.currency)) if other_open else ""
            raise Refusal(f"{customer['name']} has {len(targets)} open invoices{where}: {'; '.join(options)}. Which "
                          f"should it go to, or oldest first?{also}", "invoice_ambiguous", options=[*options, "oldest first"],
                          field="invoice", choices=[  # what each answer settles (the reference never leaves the engine)
                              *({"label": o, "ref": {"invoice": i["number"]}} for o, i in zip(options, targets)),
                              {"label": "oldest first", "ref": {"oldest_first": True}}])
    candidates = [(i["posting_date"], 1, i["number"], i["id"], False, i) for i in targets]
    if invoice is None and not on_account:
        candidates += [(i["posting_date"], 0, i["opening_sequence"], i["id"], True, i)
                       for i in opening_items
                       if i["posting_date"] <= received and (i["currency"] or ctx.currency) == pay_ccy]
    candidates.sort(key=lambda x: x[:4])
    left, allocations, opening_allocations = amount, [], []
    for _, _, _, _, is_opening, inv in candidates:
        if left <= 0:
            break
        take = min(left, to_decimal(inv["outstanding"]))
        (opening_allocations if is_opening else allocations).append((inv, take))
        left -= take
    if pay_rate is None:
        functional_amount = None
        allocation_bs = [amt for _, amt in allocations]
        allocation_gains = [quantize(Decimal(0), ctx.currency) for _ in allocations]
        exchange = None
    else:
        assert rate_spelling is not None
        functional_amount = convert_to_books(ctx, amount, pay_ccy, rate_spelling)
        allocation_bs, allocation_gains = [], []
        flocs: list[Decimal] = []
        for inv, alloc in allocations:
            closing = to_decimal(inv["outstanding"]) - alloc == 0
            if closing:
                bloc = to_decimal(inv["functional_outstanding"])
            else:
                r1_spelling = format(to_decimal(inv["rate"]), "f")
                bloc = convert_to_books(ctx, alloc, pay_ccy, r1_spelling)
            flocs.append(convert_to_books(ctx, alloc, pay_ccy, rate_spelling))
            allocation_bs.append(bloc)
        if flocs:
            # The last allocation takes the remainder, so the allocations' functional
            # amounts and the unallocated credit's add up exactly to the payment's:
            # any rounding difference goes to the last exchange gain.
            func_left = convert_to_books(ctx, left, pay_ccy, rate_spelling) if left > 0 else _zero(ctx)
            flocs[-1] = functional_amount - func_left - sum(flocs[:-1], Decimal(0))
            allocation_gains = [floc - bloc for floc, bloc in zip(flocs, allocation_bs)]
        exchange = (ledger.account_by_type(ctx, "exchange_gain_loss_realised")
                    if any(g != 0 for g in allocation_gains) else None)
    plan = PaymentPlan(customer, amount, received, bank, receivable, allocations, opening_allocations, opening_read_set, left, skipped,
                       [i for i in opening_items
                        if i["posting_date"] > received and (i["currency"] or ctx.currency) == pay_ccy]
                       if invoice is None and not on_account else [],
                       [], method, reference, pay_ccy, pay_rate, rate_spelling, rate_date, custom,
                       functional_amount, exchange, ctx.currency, allocation_bs, allocation_gains)
    ledger.check_post(ctx, received, "sales_payment", None, plan.posting_lines())  # a posting the books would refuse
    window = (received - timedelta(days=DUPLICATE_DAYS), received + timedelta(days=DUPLICATE_DAYS))
    dupes = [dict(r) for r in ctx.conn.execute(select(t.payment).where(
        t.payment.c.company_id == ctx.company_id, t.payment.c.customer_id == customer["id"],
        t.payment.c.status == "submitted").order_by(t.payment.c.posting_date, t.payment.c.number)).mappings()
        if (r["currency"] or ctx.currency) == pay_ccy and (
            (to_decimal(r["amount"]) == amount and window[0] <= r["posting_date"] <= window[1])
            or (_norm_ref(reference) and _norm_ref(r["reference"]) == _norm_ref(reference)))]
    plan.duplicates = dupes
    plan.other_open = other_open
    return plan


def record_payment(ctx: Ctx, plan: PaymentPlan, operation_key: str | None = None) -> dict:
    """Write the plan: the payment, its allocations with each invoice's outstanding and status (conditional on the
    outstanding read), the posting, the audit row. The caller holds the chain head (a card commit, or the seed)."""
    pay_id = new_id()
    number = next_number(ctx, "PAY", plan.received)
    pay_ccy = plan.currency or ctx.currency
    ctx.conn.execute(t.payment.insert().values(
        id=pay_id, company_id=ctx.company_id, number=number, customer_id=plan.customer["id"],
        posting_date=plan.received, currency=pay_ccy, amount=plan.amount, unallocated=plan.unallocated,
        rate=plan.rate, method=plan.method, reference=plan.reference, status="submitted",
        operation_key=operation_key, created_at=now()))
    for pos, (inv, amt) in enumerate(plan.allocations):
        bloc = plan.allocation_bs[pos] if pos < len(plan.allocation_bs) else amt
        ctx.conn.execute(t.allocation.insert().values(id=new_id(), company_id=ctx.company_id, payment_id=pay_id,
                                                      invoice_id=inv["id"], currency=pay_ccy, amount=amt,
                                                      functional_amount=bloc))
        new_out = to_decimal(inv["outstanding"]) - amt
        new_func_out = to_decimal(inv["functional_outstanding"]) - bloc
        res = ctx.conn.execute(t.invoice.update().where(
            t.invoice.c.id == inv["id"], t.invoice.c.outstanding == inv["outstanding"],
            t.invoice.c.functional_outstanding == inv["functional_outstanding"]).values(
            outstanding=new_out, functional_outstanding=new_func_out,
            status=invoice_status(ctx, inv, new_out, "payment")))
        if res.rowcount != 1:
            raise Refusal("That invoice changed while the payment was being saved; nothing was saved.", "conflict")
    for item, amt in plan.opening_allocations:
        ctx.conn.execute(t.opening_allocation.insert().values(id=new_id(), company_id=ctx.company_id,
            payment_id=pay_id, receivable_id=item["id"], currency=pay_ccy, amount=amt))
        opening_position.settle_customer_receivable(ctx, item, amt)
    ledger.post(ctx, plan.received, "sales_payment", pay_id, plan.posting_lines())
    audit(ctx, "record_payment", "sales_payment", pay_id, detail={"number": number, "amount": str(plan.amount)})
    return {"id": pay_id, "number": number}


def _invoice_labels(ctx: Ctx, chosen: list[dict]) -> list[str]:
    """Each invoice as a choice labels it: its number, with the old number when it has one, the customer and the total."""
    names = {r["id"]: r["name"] for r in ctx.conn.execute(select(
        m.party.c.id, m.party.c.name).where(
        m.party.c.company_id == ctx.company_id,
        m.party.c.id.in_([r["customer_id"] for r in chosen]))).mappings()}
    return [f"{r['number']} ({'old ' + r['old_number'] + ', ' if r.get('old_number') else ''}"
            f"{names.get(r['customer_id'], '')}, {fmt(to_decimal(r['total']), r['currency'])} {r['currency']})"
            for r in chosen]


def find_invoice(ctx: Ctx, said: str, field: str = "invoice") -> dict:
    """The invoice by its number, else by its old number (the number it had in earlier books), else by the last
    digits of either. Two different invoices that fit the same step refuse `invoice_unknown` with both as choices. An
    unknown number refuses the same way with the ten newest by date then number, each labelled with its number, old
    number, customer and total; the choices name the caller's `field`."""
    rows = [dict(r) for r in ctx.conn.execute(select(t.invoice).where(
        t.invoice.c.company_id == ctx.company_id)).mappings()]
    step, found = number_lookup.fitting(rows, said)
    if step == "old" and len(found) > 1:
        live = [r for r in found if r["status"] != "cancelled"]
        found = live or found
    if len(found) == 1:
        return found[0]
    if not rows:
        raise Refusal(f"I can't find invoice '{said}'. The books have no invoices.",
                      "invoice_unknown", field=field)
    if found:
        chosen = sorted(found, key=lambda r: (r["posting_date"], r["number"]), reverse=True)[:10]
        labels = _invoice_labels(ctx, chosen)
        text = (f"More than one invoice has the old number '{said}': " if step == "old"
                else f"More than one invoice ends in '{said}': ") + "; ".join(labels) + ". Which one?"
    else:
        chosen = sorted(rows, key=lambda r: (r["posting_date"], r["number"]), reverse=True)[:10]
        labels = _invoice_labels(ctx, chosen)
        text = f"I can't find invoice '{said}'."
    raise Refusal(text, "invoice_unknown", options=[r["number"] for r in chosen], field=field,
                  choices=[{"label": label, "ref": {field: r["number"]}} for label, r in zip(labels, chosen)])


def live_allocations(ctx: Ctx, invoice_id: str) -> list[dict]:
    """The allocations to an invoice of payments still standing (a reversed payment's allocations are history)."""
    return [dict(r) for r in ctx.conn.execute(
        select(t.allocation.c.amount, t.payment.c.number, t.payment.c.id.label("payment_id")).join(
            t.payment, (t.payment.c.company_id == t.allocation.c.company_id) & (t.payment.c.id == t.allocation.c.payment_id))
        .where(t.allocation.c.company_id == ctx.company_id, t.allocation.c.invoice_id == invoice_id,
               t.payment.c.status == "submitted").order_by(t.payment.c.number)).mappings()]


def standing_document(ctx: Ctx, voucher_type: str, document_id):
    """The document whose id is `document_id` (a column) still stands: its posting has no reversal posting."""
    original, reversal = m.posting.alias("doc_posting"), m.posting.alias("doc_reversal")
    return ~select(reversal.c.id).select_from(original.join(
        reversal, (reversal.c.company_id == original.c.company_id)
        & (reversal.c.reverses_posting_id == original.c.id))).where(
        original.c.company_id == ctx.company_id, original.c.voucher_type == voucher_type,
        original.c.voucher_id == document_id).exists()


def live_refunds(ctx: Ctx, invoice_id: str) -> list[dict]:
    """Each part of a refund still standing that stands on the invoice: money given back on it. Beside
    `live_allocations`, never taken off it: what stands is both lists, what is paid is their difference."""
    return [dict(r) for r in ctx.conn.execute(
        select(t.refund_allocation.c.amount, t.refund_allocation.c.payment_id, t.refund.c.number,
               t.refund.c.id.label("refund_id")).join(
            t.refund, (t.refund.c.company_id == t.refund_allocation.c.company_id)
            & (t.refund.c.id == t.refund_allocation.c.refund_id))
        .where(t.refund_allocation.c.company_id == ctx.company_id, t.refund_allocation.c.invoice_id == invoice_id,
               standing_document(ctx, "sales_refund", t.refund.c.id)).order_by(t.refund.c.number)).mappings()]


def paid_on(ctx: Ctx, invoice_id: str, payment_id: str | None = None) -> Decimal:
    """What is paid on the invoice: the payments that stand, less the money given back on it that stands. Below
    zero after a payment bounced while its refund stands. With `payment_id`, that one payment's part."""
    got = sum((to_decimal(a["amount"]) for a in live_allocations(ctx, invoice_id)
               if payment_id in (None, a["payment_id"])), Decimal(0))
    back = sum((to_decimal(r["amount"]) for r in live_refunds(ctx, invoice_id)
                if payment_id in (None, r["payment_id"])), Decimal(0))
    return got - back


def _standing_total(ctx: Ctx, table, column: str, voucher_type: str, invoice_id: str) -> Decimal:
    rows = ctx.conn.execute(select(table.c[column]).where(
        table.c.company_id == ctx.company_id, table.c.invoice_id == invoice_id,
        standing_document(ctx, voucher_type, table.c.id))).scalars().all()
    return sum((to_decimal(v) for v in rows), Decimal(0))


def new_status(total: Decimal, owed: Decimal, kept: Decimal, cuts: bool, closing: str | None = None,
               credited: bool = False) -> str:
    """An open invoice's status from its amounts, the one rule for every writer. Owing its total or more: submitted.
    Owing less: partly paid while money is kept on it (`kept`, paid less given back) or a discount or write-off
    stands (`cuts`), else submitted. Owing nothing: written off when a write-off closes it (`closing`, the document
    written now), paid when a discount closes it, credited when a credit note stands and no money is kept, else
    paid."""
    if owed == 0:
        if closing == "write_off":
            return "written_off"
        if closing == "discount":
            return "paid"
        return "credited" if kept <= 0 and credited else "paid"
    if owed >= total:
        return "submitted"
    return "partly_paid" if kept > 0 or cuts else "submitted"


def invoice_status(ctx: Ctx, inv: dict, owed: Decimal, closing: str | None = None, *, kept: Decimal = Decimal(0),
                   cuts: Decimal = Decimal(0), credits: Decimal = Decimal(0)) -> str:
    """The invoice's status once it owes `owed`, from what stands on it in the books now, changed by the document
    being written: `kept` more paid on it (less when money goes back), `cuts` more discounted or written off,
    `credits` more credited (each below zero for an undo)."""
    paid = paid_on(ctx, inv["id"]) + kept
    cut = (_standing_total(ctx, t.discount, "amount", "sales_discount", inv["id"])
           + _standing_total(ctx, t.writeoff, "amount", "sales_write_off", inv["id"]) + cuts)
    credited = _standing_total(ctx, t.credit_note, "total", "sales_credit_note", inv["id"]) + credits
    return new_status(to_decimal(inv["total"]), owed, paid, cut != 0, closing, credited != 0)


def written_off_words(inv: dict) -> str:
    return f"{inv['number']} is written off. Undo the write-off first."


@dataclass
class Reversal:
    """A cancellation or a payment reversal, checked before its card: what the books' reversal will post (the
    original posting's lines mirrored) and what changes on the documents."""
    document: dict
    reversal_date: date
    original: dict | None            # the posting reversed; none for a draft invoice
    mirror: list                     # its lines mirrored, as the posting service will write them
    invoices: list[tuple[dict, Decimal]] = None  # a payment's invoices, each with the amount given back
    opening_items: list[tuple[dict, Decimal]] = None
    stock: dict | None = None        # the invoice's own stock reversal, never a delivery's


def _check_date(ctx: Ctx, when: date) -> None:
    if when > ctx.today:
        raise Refusal("A reversal can't be dated in the future.", "future_date")


def _standing_on(ctx: Ctx, table, voucher_type: str, invoice_id: str) -> bool:
    """Whether a document of the table stands on the invoice: its posting has no reversal posting."""
    original, reversal = m.posting.alias("original"), m.posting.alias("reversal")
    return ctx.conn.execute(select(table.c.id).where(
        table.c.company_id == ctx.company_id, table.c.invoice_id == invoice_id,
        ~select(reversal.c.id).select_from(original.join(
            reversal, (reversal.c.company_id == original.c.company_id)
            & (reversal.c.reverses_posting_id == original.c.id))).where(
            original.c.company_id == table.c.company_id, original.c.voucher_type == voucher_type,
            original.c.voucher_id == table.c.id).exists())).first() is not None


def netting_final(ctx: Ctx, deposit_id: str) -> dict | None:
    """The final invoice, not cancelled, that holds a line taking this deposit invoice off, else None. A final
    whose whole credit note stands (its line puts the deposit back) takes the deposit off no more."""
    cn, cnl = t.credit_note, t.credit_note_line
    put_back = select(cnl.c.id).select_from(cnl.join(
        cn, (cn.c.company_id == cnl.c.company_id) & (cn.c.id == cnl.c.credit_note_id))).where(
        cnl.c.company_id == ctx.company_id, cnl.c.deposit_invoice_id == deposit_id,
        cn.c.invoice_id == t.invoice.c.id, note_standing(ctx, cnl.c.credit_note_id)).exists()
    row = ctx.conn.execute(select(t.invoice.c.id, t.invoice.c.number).select_from(
        t.invoice_line.join(t.invoice, (t.invoice.c.company_id == t.invoice_line.c.company_id)
                            & (t.invoice.c.id == t.invoice_line.c.invoice_id))).where(
        t.invoice_line.c.company_id == ctx.company_id, t.invoice_line.c.deposit_invoice_id == deposit_id,
        t.invoice.c.status != "cancelled", ~put_back).order_by(t.invoice.c.number)).mappings().first()
    return dict(row) if row is not None else None


def _counted(ctx: Ctx, posting_id: str) -> dict:
    """The assets whose standing disposal counts a line of the posting as the proceeds of a sale, and the line each
    counts; none when the fixed assets app is off in these books."""
    try:
        return call_service(ctx, "sales", "fixed_assets.disposals_of_posting", {"posting_id": posting_id})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return {"proceeds": [], "lines": []}


def _sale_of(assets: list[str]) -> tuple[str, str]:
    """"asset A" and "disposal", or "assets A, B" and "disposals", as the held refusals name them."""
    names = ", ".join(assets)
    return (f"asset {names}", "disposal") if len(assets) == 1 else (f"assets {names}", "disposals")


def _and_list(words: list[str]) -> str:
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


def refuse_if_counted(ctx: Ctx, number: str, posting_id: str) -> None:
    """The refusal while a disposal that still stands counts a line of the invoice as the proceeds of a sale:
    cancelling would take that income away a second time. It names the assets and the way out, reversing the
    disposal first; none when the fixed assets app is off in these books."""
    counted = _counted(ctx, posting_id)["proceeds"]
    if counted:
        sale, back = _sale_of(counted)
        raise Refusal(f"{number} is counted as the proceeds of the sale of {sale}, so it cannot be cancelled. "
                      f"Reverse the {back} of {', '.join(counted)} first, then cancel the invoice.",
                      "held_by_disposal")


def _income_lines(ctx: Ctx, posting_id: str) -> dict:
    """The ledger lines of an invoice's posting that credit income, by line number."""
    entry, account = m.ledger_entry, m.account
    rows = ctx.conn.execute(select(
        entry.c.line_no, entry.c.account_id, entry.c.dimension_set_id, entry.c.functional_credit).join(
        account, (account.c.company_id == entry.c.company_id) & (account.c.id == entry.c.account_id)).where(
        entry.c.company_id == ctx.company_id, entry.c.posting_id == posting_id,
        account.c.root_type == "income").order_by(entry.c.line_no)).all()
    return {r.line_no: r for r in rows if to_decimal(r.functional_credit) > 0}


def refuse_if_income_counted(ctx: Ctx, inv: dict, line_ids: list[str] | None) -> None:
    """The refusal of a credit note (`line_ids`: the invoice lines it credits) or of a discount (None: it is on the
    invoice as a whole) while a disposal that still stands counts the income it would take back. Invoice lines that
    post to one income line together are held together."""
    posting_id = ctx.conn.execute(select(m.posting.c.id).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == "sales_invoice",
        m.posting.c.voucher_id == inv["id"])).scalar_one_or_none()
    if posting_id is None:
        return
    counted = _counted(ctx, posting_id)["lines"]
    if not counted:
        return
    income = {n: (r.account_id, r.dimension_set_id) for n, r in _income_lines(ctx, posting_id).items()}
    sales_id = ledger.account_by_number(ctx, SALES)["id"]
    lines = [(n, ln["id"], (ln["account_id"] or sales_id, ln["dimension_set_id"]))
             for n, ln in enumerate(invoice_lines(ctx, inv["id"]), 1)]
    credited = None if line_ids is None else {key for _, i, key in lines if i in line_ids}
    assets, held = [], []
    for row in counted:
        key = income[row["line"]]
        # a credited line with no income line of its own cannot be told apart from a counted one
        if credited is None or key in credited or credited - set(income.values()):
            assets.append(row["asset"])
            held.append(key)
    if not assets:
        return
    why = ""
    for key in dict.fromkeys(held):
        group = [str(n) for n, _, other in lines if other == key]
        if len(group) > 1:
            why += f" Its lines {_and_list(group)} post to one income line together."
    sale, back = _sale_of(assets)
    names = ", ".join(assets)
    what, then = (("a discount", "give the discount") if line_ids is None
                  else ("a credit note", "credit the invoice"))
    same, counts = ("line", "counts") if len(assets) == 1 else ("lines", "count")
    # a held shop row shows these words as one card line, so they stay short (the card's limit for a value)
    raise Refusal(f"{inv['number']} has income counted for the sale of {sale}, so {what} cannot take it back.{why} "
                  f"Reverse the {back} of {names} first, then {then}, then dispose of {names} again and count the "
                  f"same invoice {same}, which then {counts} only what is left. Scrap if nothing is left.",
                  "held_by_disposal")


def _standing_postings(ctx: Ctx, voucher_type: str, table, invoice_id: str, amount) -> dict:
    """The postings of the invoice's documents of one type that no reversal posting undoes, each with the
    document's amount."""
    original, reversal = m.posting, m.posting.alias("undone_by")
    return dict(ctx.conn.execute(select(original.c.id, amount).join(
        table, (table.c.company_id == original.c.company_id) & (table.c.id == original.c.voucher_id)).where(
        original.c.company_id == ctx.company_id, original.c.voucher_type == voucher_type,
        table.c.invoice_id == invoice_id,
        ~select(reversal.c.id).where(reversal.c.company_id == original.c.company_id,
                                     reversal.c.reverses_posting_id == original.c.id).exists())).all())


class TakenLine(ServiceModel):
    line: int
    amount: str


class IncomeLeftIn(ServiceModel):
    posting_id: str
    line: int
    taken: list[TakenLine] = []  # what other standing disposals already count of this invoice's income lines


class IncomeLeftOut(ServiceModel):
    invoice: str
    amount: str
    given_back: str
    unsure: str
    left: str
    others: list[int]  # the invoice's other income lines of which something is left to count


def income_left(ctx: Ctx, inp: IncomeLeftIn) -> dict:
    """What is left of one income line of an invoice, in books currency, after every standing credit note and
    discount. A credit note comes off the income line of the invoice lines it credits, before tax. Where the invoice
    has several income lines, the books cannot tell which one a discount belongs to, so all of it comes off the line
    asked about, less what the disposals in `taken` already left uncounted for it."""
    posting = ctx.conn.execute(select(m.posting).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.id == inp.posting_id,
        m.posting.c.voucher_type == "sales_invoice")).mappings().one()
    inv = ctx.conn.execute(select(t.invoice).where(
        t.invoice.c.company_id == ctx.company_id, t.invoice.c.id == posting["voucher_id"])).mappings().first()
    inv = inv or {"id": "", "number": ""}  # a posting with no invoice document has nothing given back
    income = _income_lines(ctx, inp.posting_id)
    zero = _zero(ctx)
    off = {n: zero for n in income}  # what the books place on each income line
    unsure = zero  # given back, on a line the books cannot tell
    notes = _standing_postings(ctx, "sales_credit_note", t.credit_note, inv["id"], t.credit_note.c.total)
    entry, account = m.ledger_entry, m.account
    # a credit note's sales figure, before tax: one debit per account and set of tags, as the invoice's income
    # lines are. A debit on an account that an income line credits belongs to the lines of that account; goods
    # taken back to the returns account belong to the lines that no line without an item posted to by name.
    own = {ln["account_id"] for ln in invoice_lines(ctx, inv["id"]) if ln["item_id"] is None and ln["account_id"]}
    credited_accounts = {line.account_id for line in income.values()}
    for r in ctx.conn.execute(select(entry.c.account_id, entry.c.dimension_set_id, entry.c.functional_debit).join(
            account, (account.c.company_id == entry.c.company_id) & (account.c.id == entry.c.account_id)).where(
            entry.c.company_id == ctx.company_id, entry.c.posting_id.in_(list(notes)),
            or_(account.c.root_type == "income", account.c.account_type == "sales_returns"))):
        if r.account_id in credited_accounts:
            pool = {n: line for n, line in income.items() if line.account_id == r.account_id}
        else:
            pool = {n: line for n, line in income.items() if line.account_id not in own} or income
        on = [n for n, line in pool.items() if len(pool) == 1 or line.dimension_set_id == r.dimension_set_id]
        if len(on) == 1:
            off[on[0]] += to_decimal(r.functional_debit)
        else:
            unsure += to_decimal(r.functional_debit)
    # a discount is on the invoice as a whole
    for discount in _standing_postings(ctx, "sales_discount", t.discount, inv["id"], t.discount.c.amount).values():
        if len(income) == 1:
            off[next(iter(income))] += to_decimal(discount)
        else:
            unsure += to_decimal(discount)
    taken = {tk.line: to_decimal(tk.amount) for tk in inp.taken if tk.line in income}

    def figures_of(number: int) -> dict:
        amount = to_decimal(income[number].functional_credit)
        borne = sum((max(zero, to_decimal(income[n].functional_credit) - off[n] - counted)
                     for n, counted in taken.items() if n != number), zero)
        placed = min(off[number], amount)
        cannot_tell = min(max(zero, unsure - borne), amount - placed)
        return dict(amount=amount, given_back=placed + cannot_tell, unsure=cannot_tell,
                    left=amount - placed - cannot_tell)

    others = [n for n in income if n != inp.line and n not in taken and figures_of(n)["left"] > 0]
    return {"invoice": inv["number"], "others": others,
            **{name: canonical(value, ctx.currency) for name, value in figures_of(inp.line).items()}}


def _undoable_refund(ctx: Ctx, numbers: list[str]) -> str | None:
    """The first of these refunds whose undo works now, else None."""
    from .reverse_documents import plan_refund as plan_refund_undo

    for number in numbers:
        try:
            plan_refund_undo(ctx, number, ctx.today)
        except Refusal:
            continue
        return number
    return None


def plan_cancel(ctx: Ctx, inv: dict, when: date) -> Reversal:
    if inv["status"] == "cancelled":
        raise Refusal(f"{inv['number']} is already cancelled.", "already_cancelled")
    if inv["status"] == "written_off":
        raise Refusal(f"{inv['number']} is written off, so it can't be cancelled. Undo the write-off first.",
                      "is_written_off", next_action="reverse_write_off")
    final = netting_final(ctx, inv["id"])
    if final is not None:
        raise Refusal(f"{inv['number']} is a deposit that {final['number']} takes off; cancel "
                      f"{final['number']} first.", "deposit_netted")
    # What stands is two lists, each asked on its own: the payments and the money given back on the invoice.
    # Paid less given back can be zero while both stand, and the invoice would then come back after a bounce.
    live = live_allocations(ctx, inv["id"])
    back = live_refunds(ctx, inv["id"])
    if back:
        refunds = list(dict.fromkeys(r["number"] for r in back))
        names = ", ".join(f"{n} ({fmt(sum((to_decimal(r['amount']) for r in back if r['number'] == n), Decimal(0)), ctx.currency)})"
                          for n in refunds)
        paid = (f" and payments applied: {', '.join(a['number'] for a in live)}" if live else "")
        first = _undoable_refund(ctx, refunds)
        if first is not None:
            then = f", then reverse {live[0]['number']}" if live else ""
            way = f"Undo {first} first (\"reverse_refund {first}\"){then}, then cancel the invoice."
            raise Refusal(f"{inv['number']} has money given back on it: {names}{paid}. {way}", "has_refunds",
                          next_action="reverse_refund", options=[first])
        if live:
            raise Refusal(f"{inv['number']} has money given back on it: {names}{paid}. Reverse "
                          f"{live[0]['number']} first (\"reverse {live[0]['number']}\"), then undo {refunds[0]}, then "
                          "cancel the invoice.", "has_refunds", next_action="reverse_payment")
    if live:
        names = ", ".join(f"{a['number']} ({fmt(a['amount'], ctx.currency)})" for a in live)
        first = live[0]["number"]
        raise Refusal(f"{inv['number']} has payments applied: {names}. Reverse those first (\"reverse {first}\"), "
                      "then cancel the invoice.", "has_payments")
    # Credit notes stand against the whole invoice, including service lines which have no
    # stock return for the stock reversal planner to notice. They cannot be cancelled here.
    # Only standing documents count: one whose reversal posting exists no longer stands against the invoice.
    if _standing_on(ctx, t.credit_note, "sales_credit_note", inv["id"]):
        raise Refusal(f"{inv['number']} has credit notes applied; it can't be cancelled.", "has_credit_notes",
                      next_action="reverse_credit_note")
    if _standing_on(ctx, t.discount, "sales_discount", inv["id"]):
        raise Refusal(f"{inv['number']} has discounts applied, so it can't be cancelled.", "has_discounts",
                      next_action="reverse_discount")
    if _standing_on(ctx, t.writeoff, "sales_write_off", inv["id"]):
        raise Refusal(f"{inv['number']} has write-offs applied, so it can't be cancelled.", "has_writeoffs",
                      next_action="reverse_write_off")
    if inv["status"] == "draft":
        return Reversal(inv, when, None, [])
    _check_date(ctx, when)
    original = ledger.posting_for_voucher(ctx, "sales_invoice", inv["id"])
    refuse_if_counted(ctx, inv["number"], original["id"])
    mirror = ledger.check_reverse(ctx, original["id"], when)
    from . import stock_sales

    return Reversal(inv, when, original, mirror,
                    stock=stock_sales.preview_invoice_reversal(ctx, inv["id"], when))


class VoucherLineIdsIn(ServiceModel):
    voucher_type: Literal["sales_invoice", "sales_credit_note"]
    voucher_id: str


class VoucherLineIdsOut(ServiceModel):
    line_ids: list[str]


def voucher_line_ids(ctx: Ctx, inp: VoucherLineIdsIn) -> dict:
    """Read the company's line IDs for one invoice or credit note."""
    if inp.voucher_type == "sales_invoice":
        line, parent_id = t.invoice_line, t.invoice_line.c.invoice_id
    else:
        line, parent_id = t.credit_note_line, t.credit_note_line.c.credit_note_id
    ids = ctx.conn.execute(select(line.c.id).where(
        line.c.company_id == ctx.company_id, parent_id == inp.voucher_id).order_by(line.c.id)).scalars().all()
    return {"line_ids": ids}


SERVICES = [Service("voucher_line_ids", "read", VoucherLineIdsIn, VoucherLineIdsOut, voucher_line_ids),
            Service("income_left", "read", IncomeLeftIn, IncomeLeftOut, income_left)]


def cancel_invoice(ctx: Ctx, plan: Reversal, operation_key: str | None = None) -> dict:
    """The reversal first, so the database can check it (sales_0002), then the invoice cancelled. The caller holds
    the chain head. An order invoice gives its order its status back: the order's status is recomputed
    in the same transaction, so it does not show completed while it has goods to invoice. An invoice converted
    from a quote gives its quote back: the quotes plugin's service, in the same transaction, opens the
    quote again with its link cleared, so it can be converted or changed again (only submitted
    documents count)."""
    from . import stock_sales as ss

    inv = plan.document
    if plan.original is not None:
        if plan.stock and plan.stock["mirror_entries"]:
            ss.stock(ctx, "reverse_movements",
                     original={"voucher_type": "sales_invoice", "voucher": inv["id"]},
                     reversal_date=plan.reversal_date.isoformat(),
                     reversal={"voucher_type": "sales_invoice_reversal", "voucher": inv["id"]})
        ledger.reverse(ctx, plan.original["id"], plan.reversal_date)
    else:
        try:
            call_service(ctx, "sales", "tax.remove_unposted",
                         {"voucher_type": "sales_invoice", "voucher_id": inv["id"],
                          "voucher_line_ids": voucher_line_ids(
                              ctx, VoucherLineIdsIn(voucher_type="sales_invoice",
                                                    voucher_id=inv["id"]))["line_ids"]})
        except Refusal as exc:
            if exc.code != "plugin_not_enabled":
                raise
    res = ctx.conn.execute(t.invoice.update().where(t.invoice.c.id == inv["id"],
                                                    t.invoice.c.status == inv["status"]).values(
        status="cancelled", outstanding=quantize(Decimal(0), inv["currency"] or ctx.currency),
        functional_outstanding=_zero(ctx), cancel_operation_key=operation_key))
    if res.rowcount != 1:
        raise Refusal("That invoice changed while it was being cancelled; nothing was saved.", "conflict")
    for order_id in ctx.conn.execute(select(t.order.c.id).distinct().select_from(
            t.invoice_line.join(t.invoice_delivery,
                              t.invoice_delivery.c.invoice_line_id == t.invoice_line.c.id).join(
                t.delivery_line, t.delivery_line.c.id == t.invoice_delivery.c.delivery_line_id).join(
                t.order_line, t.order_line.c.id == t.delivery_line.c.order_line_id).join(
                t.order, t.order.c.id == t.order_line.c.order_id)).where(
            t.invoice_line.c.company_id == ctx.company_id, t.invoice_line.c.invoice_id == inv["id"],
            t.invoice_delivery.c.company_id == ctx.company_id, t.delivery_line.c.company_id == ctx.company_id,
            t.order_line.c.company_id == ctx.company_id,
            t.order.c.company_id == ctx.company_id)).scalars().all():
        ss.set_order_status(ctx, ss.lock_order(ctx, order_id))
    invoice = {"invoice_id": inv["id"], "invoice_number": inv["number"]}
    if call_service(ctx, "sales", "sales_quotes.invoice_estimate", invoice)["ordered"]:
        call_service(ctx, "sales", "sales_quotes.reopen_estimate", invoice)
    audit(ctx, "cancel_invoice", "sales_invoice", inv["id"], detail={"number": inv["number"]})
    return {"number": inv["number"]}


def find_payment(ctx: Ctx, said: str) -> dict:
    s_ = said.strip().upper()
    rows = [dict(r) for r in ctx.conn.execute(select(t.payment).where(t.payment.c.company_id == ctx.company_id)).mappings()]
    exact = [r for r in rows if r["number"].upper() == s_]
    if exact:
        return exact[0]
    tail = [r for r in rows if s_.isdigit() and r["number"].endswith(f"-{int(s_):05d}")]
    if len(tail) == 1:
        return tail[0]
    if len(tail) > 1:
        raise Refusal(f"More than one payment ends in {said}: {', '.join(r['number'] for r in tail)}. Which one?",
                      "payment_ambiguous", options=[r["number"] for r in tail], field="payment",
                      choices=[{"label": r["number"], "ref": {"payment": r["number"]}} for r in tail])
    raise Refusal(f"I can't find payment '{said}'.", "payment_unknown")


def payment_option(ctx: Ctx, pay: dict, paid: str) -> str:
    """A payment as a question names it: its number, amount and date, and what it paid."""
    return f"{pay['number']} ({fmt(pay['amount'], ctx.currency)}, {pay['posting_date']:%d %b %Y}{paid})"


def plan_reverse_payment(ctx: Ctx, pay: dict, when: date) -> Reversal:
    if pay["status"] == "cancelled":
        raise Refusal(f"{pay['number']} is already reversed.", "already_reversed")
    _check_date(ctx, when)
    original = ledger.posting_for_voucher(ctx, "sales_payment", pay["id"])
    mirror = ledger.check_reverse(ctx, original["id"], when)
    rows = ctx.conn.execute(select(t.allocation.c.amount, t.invoice).join(
        t.invoice, (t.invoice.c.company_id == t.allocation.c.company_id) & (t.invoice.c.id == t.allocation.c.invoice_id))
        .where(t.allocation.c.payment_id == pay["id"]).order_by(t.invoice.c.posting_date, t.invoice.c.number)).mappings()
    invoices = [({k: v for k, v in r.items() if k != "amount"}, to_decimal(r["amount"])) for r in rows]
    shut = next((inv for inv, _ in invoices if inv["status"] == "written_off"), None)
    if shut is not None:  # a written-off invoice takes no undo but the undo of its write-off
        raise Refusal(f"{pay['number']} paid {shut['number']}, which is written off. Undo the write-off of "
                      f"{shut['number']} first.", "is_written_off", next_action="reverse_write_off")
    rows = ctx.conn.execute(select(t.opening_allocation.c.amount.label("applied"), m.customer_opening_receivable).join(
        m.customer_opening_receivable, (m.customer_opening_receivable.c.company_id == t.opening_allocation.c.company_id)
        & (m.customer_opening_receivable.c.id == t.opening_allocation.c.receivable_id)).where(
        t.opening_allocation.c.company_id == ctx.company_id, t.opening_allocation.c.payment_id == pay["id"])
        .order_by(m.customer_opening_receivable.c.posting_date, m.customer_opening_receivable.c.opening_sequence)).mappings()
    items = [({k: v for k, v in r.items() if k != "applied"}, to_decimal(r["applied"])) for r in rows]
    for item, _ in items:
        opening_dependencies(ctx, item, receivable_account(ctx))
    return Reversal(pay, when, original, mirror, invoices, items)


def reverse_payment(ctx: Ctx, plan: Reversal, operation_key: str | None = None, reason: str | None = None) -> dict:
    """The reversal posting first, then the payment marked reversed, then each invoice it paid owes its share
    again (conditional on the outstanding read). The caller holds the chain head."""
    pay = plan.document
    ledger.reverse(ctx, plan.original["id"], plan.reversal_date)
    res = ctx.conn.execute(t.payment.update().where(t.payment.c.id == pay["id"], t.payment.c.status == "submitted")
                           .values(status="cancelled", cancel_operation_key=operation_key))
    if res.rowcount != 1:
        raise Refusal("That payment changed while it was being reversed; nothing was saved.", "conflict")
    stored_bs = {
        row["invoice_id"]: to_decimal(row["functional_amount"])
        for row in ctx.conn.execute(select(
            t.allocation.c.invoice_id, t.allocation.c.functional_amount).where(
            t.allocation.c.company_id == ctx.company_id,
            t.allocation.c.payment_id == pay["id"])).mappings()
    }
    for inv, amt in plan.invoices:
        bloc = stored_bs.get(inv["id"], amt)
        out = to_decimal(inv["outstanding"]) + amt
        func_out = to_decimal(inv["functional_outstanding"]) + bloc
        res = ctx.conn.execute(t.invoice.update().where(
            t.invoice.c.id == inv["id"], t.invoice.c.outstanding == inv["outstanding"],
            t.invoice.c.functional_outstanding == inv["functional_outstanding"]).values(
            outstanding=out, functional_outstanding=func_out,
            status=invoice_status(ctx, inv, out)))
        if res.rowcount != 1:
            raise Refusal("That invoice changed while the payment was being reversed; nothing was saved.", "conflict")
    for item, amt in plan.opening_items:
        opening_position.restore_customer_receivable(ctx, item, amt)
    # The reversed voucher leaves every bank line link: its lines can be matched again. A host without the bank
    # plugin skips this (no bank code, no bank links); books with the bank plugin off refuse plugin_not_enabled.
    # Deletes happen only inside an approved reversal: a direct call outside a commit unlinks nothing.
    from erpclaw_core.approvals import committing
    if is_enabled(ctx.conn, "bank") and committing(ctx) is not None:
        try:
            call_service(ctx, "sales", "bank.unlink_voucher", {
                "voucher_type": "sales_payment", "voucher_id": pay["id"], "number": pay["number"]})
        except Refusal as exc:
            if exc.code != "plugin_not_enabled":
                raise
    audit(ctx, "reverse_payment", "sales_payment", pay["id"], detail={"number": pay["number"], "reason": reason or ""})
    return {"number": pay["number"]}


def undo_provider_rows(ctx: Ctx, voucher_type: str, number: str) -> None:
    """A card payment or refund the payments plugin posted as this document reads undone, in the approved commit of
    the owner's own undo (never inside a payments card, whose refund reverses a payment itself). A host without
    the payments plugin skips this; books with it off have no such row."""
    from erpclaw_core.approvals import committing
    if not is_enabled(ctx.conn, "payments") or committing(ctx) is None:
        return
    try:
        call_service(ctx, "sales", "payments.document_undone", {"voucher_type": voucher_type, "number": number})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise


def customer_name(ctx: Ctx, customer_id: str) -> str:
    return ctx.conn.execute(select(m.party.c.name).where(m.party.c.id == customer_id)).scalar_one()

"""An exchange rate that a person names for one entry, against the rate stored for that day.

One rule for every write that takes a rate, in one place. A person may name the rate of a foreign entry (an invoice,
a bill, a payment in or out, a revaluation), and a draft keeps the rate it was made with until its submit. Such a
rate is the person's word, not the books', so:

1. the card always asks: no posting limit lets it post at once;
2. the amount for an approval rule is the higher of two: the entry at the named rate, and the same entry at the
   rate stored for that day (with no stored rate, the named one counts, and the card still asks);
3. the card warns when the named rate is more than 5 percent away from the stored one, with both rates and what
   the entry comes to at each.

Each write notes the rate it took that a person named (or that a draft keeps) on its preview's context, under
`KEY`, as {"currency", "rate"}; while the context holds `STORED`, it takes the rate stored for that day instead,
and notes that one. The apps do this with their own small helper and these two keys (an app imports no more of the
core than the contract page lists); the core's own supplier payment uses `taken`. The card maker
(`approvals._preview`) makes the same preview once more at the stored rates (`at_stored`), and `apply` puts the
rule on the card. `FIELDS` lists the request field of every write that takes a rate; a test walks every write and
fails on a rate field that is not listed.
"""
from __future__ import annotations

from decimal import Decimal

from .common import Ctx, Refusal

# The write actions whose request may name an exchange rate, by the field that holds it.
FIELDS = {"create_invoice": "rate", "record_bill": "rate", "pay_supplier": "rate", "record_payment": "rate",
          "revalue_open_balances": "rates"}
# The write actions that post a draft at the rate the draft keeps.
DRAFT_SUBMITS = ("submit_invoice", "submit_bill")

KEY = "named_rates"  # the named rates of the preview being made
STORED = "named_rates_stored"  # set while the preview is made again at the stored rates
LOOKUP = "currency.lookup_rate"
# How far the named rate may be from the stored one before the card warns: a share of the stored rate.
NEAR = Decimal("0.05")
ASK_CLASS = "ask"


def _stored(ctx: Ctx, caller: str, currency: str, day) -> str | None:
    """The rate stored for the currency on that day, through the caller's own declared read; None with none."""
    from .plugins import call_service

    try:
        found = call_service(ctx, caller, LOOKUP, {"currency": currency, "date": day.isoformat()})
    except Refusal as exc:
        if exc.code == "no_rate":
            return None
        raise
    return found["rate"]


def _note(ctx: Ctx, currency: str, rate: str) -> None:
    ctx.extra.setdefault(KEY, []).append({"currency": currency, "rate": rate})


def _at_stored(ctx: Ctx, caller: str, currency: str, day) -> str:
    """The stored rate, while the preview is made again at the stored rates; none stored ends that preview."""
    stored = _stored(ctx, caller, currency, day)
    if stored is None:
        raise Refusal(f"No rate for {currency} is stored for that day.", "no_rate")
    _note(ctx, currency, stored)
    return stored


def noted(ctx: Ctx) -> list[dict]:
    """The named rates noted so far on this context, for a card made later from the same plan."""
    return list(ctx.extra.get(KEY, []))


def note_again(ctx: Ctx, rates: list[dict]) -> None:
    """Note again the rates a plan made before took, when the card is made from that plan."""
    for one in rates:
        _note(ctx, one["currency"], one["rate"])


def at_stored_now(ctx: Ctx) -> bool:
    """Whether the preview being made is the one at the stored rates."""
    return bool(ctx.extra.get(STORED))


def taken(ctx: Ctx, caller: str, currency: str, day, named: str) -> str:
    """The rate a foreign entry takes when the person named one: the named rate, noted for the card's rule. While
    the card maker makes the preview again at the stored rates, the stored rate of that day."""
    if ctx.extra.get(STORED):
        return _at_stored(ctx, caller, currency, day)
    _note(ctx, currency, named)
    return named


# A refusal at the stored rates that says the entry comes to nothing there: its amount at the stored rates is zero.
NOTHING_AT_STORED = ("nothing_to_revalue",)


def at_stored(ctx: Ctx, contract, inp) -> tuple[Decimal | None, list[dict]]:
    """The amount the same preview states at the rates stored for that day, with those rates in the order they
    were taken; (None, []) when no rate is stored for that day, and zero when the entry comes to nothing at the
    stored rates. Any other refusal there refuses the entry with its own words: an entry that the books refuse at
    the stored rate (a budget that stops it) never gets past a rule at a lower named rate. The context is left as
    it was."""
    saved = dict(ctx.extra)
    ctx.extra.pop(KEY, None)
    ctx.extra[STORED] = True
    try:
        preview = contract.preview(ctx, inp)
        rates = list(ctx.extra.get(KEY, []))
    except Refusal as refused:
        if refused.code == "no_rate":
            return None, []
        if refused.code in NOTHING_AT_STORED:
            return Decimal(0), []
        raise
    finally:
        ctx.extra.clear()
        ctx.extra.update(saved)
    needs = getattr(preview, "needs", None)
    amount = getattr(needs, "amount", None)
    return (amount if isinstance(amount, Decimal) else None), rates


def warning(ctx: Ctx, named: dict, stored: dict, at_named: Decimal, at_stored_amount: Decimal) -> tuple[str, list]:
    """The card's warning for a named rate far from the stored one, with its two figures in books money."""
    from .contracts import Shown
    from .money import fmt_rate

    sh = Shown(ctx.currency)
    code, books = named["currency"], ctx.currency
    said, kept = fmt_rate(Decimal(named["rate"]), books), fmt_rate(Decimal(stored["rate"]), books)
    sh.warning(f"The rate you named, 1 {code} = {said} {books}, is more than 5% away from the rate stored "
               f"for that day, 1 {code} = {kept} {books}. This comes to {sh.amount(at_named)} {books} at "
               f"the named rate and {sh.amount(at_stored_amount)} {books} at the stored rate.")
    card = sh.card().as_dict()
    return card["warnings"][0], card["amounts"]


def far(named: dict, stored: dict) -> bool:
    """Whether the named rate is more than 5 percent away from the stored one."""
    s, n = Decimal(stored["rate"]), Decimal(named["rate"])
    return s > 0 and abs(n - s) > s * NEAR


def _once(rates: list[dict]) -> list[dict]:
    """The rates in the order taken, each currency once (a preview may resolve its rate more than once)."""
    seen: dict[str, dict] = {}
    for one in rates:
        seen.setdefault(one["currency"], one)
    return list(seen.values())


def apply(ctx: Ctx, contract, inp, card: dict, stated: dict | None) -> tuple[dict | None, str | None]:
    """The rule for a preview that took a named rate: the warnings go on the card, and the answer is the stated
    need with the higher amount and the class that makes the card ask. Without a named rate, both as they were."""
    named = _once(ctx.extra.pop(KEY, []))
    if not named:
        return stated, None
    amount, stored = at_stored(ctx, contract, inp)
    if stated is not None and "amount" in stated and amount is not None:
        at_named = Decimal(stated["amount"])
        if amount > at_named:
            from .approval_needs import format_amount

            stated = {**stated, "amount": format_amount(amount, ctx.currency)}
        by_currency = {one["currency"]: one for one in _once(stored)}
        for one in named:
            other = by_currency.get(one["currency"])
            if other is not None and far(one, other):
                text, figures = warning(ctx, one, other, at_named, amount)
                index = len(card.get("warnings") or [])
                card["warnings"] = [*(card.get("warnings") or []), text]
                card["amounts"] = [*card.get("amounts", []), *({**a, "index": index} for a in figures)]
    return stated, ASK_CLASS

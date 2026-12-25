"""Where the tax of an order or a quote comes, in words: on top of its prices when it is made into an invoice, or in
them.

An order and a quote carry no tax. The invoice made from one takes the tax of each item (or the normal tax of the
books), and the form of that tax, in the price or on top, decides if the invoice comes to more than the order. This
asks the tax app the question the invoice will ask, for each line at its kept rate (a rate that the customer's list
gave is a list price, any other is compared with the item's own price), and says the answer in one sentence for each
form. A line whose tax is not known, or whose form would be a guess, adds nothing: no words are better than a wrong
one. The card and the paper of an order and of a quote carry these words.
"""
from __future__ import annotations

from pydantic import Field

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.money import to_decimal

from . import service as s


def _names(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def kept_tax_words(ctx: Ctx, customer_id: str, lines: list[dict]) -> list[str]:
    """The sentences for these lines, each `{"item_id", "rate", "listed"}` (the mark of an order or quote line: yes,
    no or none). Nothing when the tax app is off, or no line has a tax that is known."""
    if not lines or not s.tax_on(ctx):
        return []
    request = {"customer_id": customer_id, "document": "invoice", "date": ctx.today.isoformat(),
               "currency": ctx.currency, "place": "invoice", "kept_from": "order"}
    asked = [{"line": n, "net": format(to_decimal(ln["rate"]), "f"), "quantity": "1", "taxes": [],
              "item_id": ln["item_id"], "rate": format(to_decimal(ln["rate"]), "f"),
              "price_from": s.kept_price_from(ln.get("listed"))} for n, ln in enumerate(lines, 1)]
    answers = [a for a in s._draft_compute(ctx, request, asked) if a is not None and not a.get("ask")]
    taxes = {tax["tax_id"]: tax["tax"] for a in answers for tax in a["taxes"] if to_decimal(tax["amount"]) != 0}
    included = s._price_included(ctx, sorted(taxes))
    on_top = sorted({name for tid, name in taxes.items() if not included.get(tid)})
    in_price = sorted({name for tid, name in taxes.items() if included.get(tid)})
    words = []
    if on_top:
        words.append(f"{_names(on_top)} {'comes' if len(on_top) == 1 else 'come'} on top on the invoice.")
    if in_price:
        words.append(f"{_names(in_price)} {'is' if len(in_price) == 1 else 'are'} in these prices.")
    return words


def read_rows(ctx: Ctx, customer_id: str, item_ids: list[str]) -> list[tuple[str, str]]:
    """The rows the words depend on: what the items and the books hold, and the customer's exemption, so that a
    card waiting on them ends when one changes."""
    if not s.tax_on(ctx):
        return []
    rows = s.item_tax_row_ids(ctx, item_ids)
    exempt = s.exempt_row_id(ctx, customer_id)
    return rows + ([("tax_exempt_party", exempt)] if exempt is not None else [])


class KeptLineIn(ServiceModel):
    item_id: str
    rate: str  # exact decimal text
    listed: str | None = None  # "yes" or "no": whether the customer's price list gave the rate; none on an old line


class TaxWordsIn(ServiceModel):
    customer_id: str
    lines: list[KeptLineIn] = Field(default_factory=list, max_length=200)


class TaxWordsOut(ServiceModel):
    words: list[str]
    read_rows: list[list[str]]  # the rows a card that carries these words depends on


def tax_words_fn(ctx: Ctx, inp: TaxWordsIn) -> dict:
    """The words for the lines of an order or a quote, for the apps that show them."""
    return {"words": kept_tax_words(ctx, inp.customer_id, [ln.model_dump() for ln in inp.lines]),
            "read_rows": [list(r) for r in read_rows(ctx, inp.customer_id, [ln.item_id for ln in inp.lines])]}


SERVICES = [Service("tax_words", "read", TaxWordsIn, TaxWordsOut, tax_words_fn)]

"""A made-up read and a made-up write, outside any test file: the engine's way of making an answer and a card, with
their figures in or out of the order of their text."""
from __future__ import annotations

from erpclaw_core.contracts import Card, CardAmount, Contract, Input, Preview, Result, Shown, WriteContract


class Order(Input):
    order: str = "in order"


def planted_read(ctx, inp):
    """Its text names 40.00 first and 15.00 second; `order` says in which order its amounts list them."""
    shown = Shown("USD")
    text = f"Due {shown.amount('40.00', what='due')}, paid {shown.amount('15.00', what='paid')}."
    amounts = shown.amounts if inp.order == "in order" else list(reversed(shown.amounts))
    return Result(text, amounts=amounts)


def planted_outcome(ctx, inp, key):
    """A write's outcome whose amounts stand out of the order of its text."""
    shown = Shown("USD")
    text = f"Recorded {shown.amount('40.00', what='due')}, paid {shown.amount('15.00', what='paid')}."
    return Result(text, amounts=list(reversed(shown.amounts)))


def planted_preview(ctx, inp):
    """Its line shows 40.00; out of order, its amount says 41.00."""
    value = "40.00" if inp.order == "in order" else "41.00"
    card = Card("Made up", [("Total", "40.00")], [], currency="USD", amounts=[
        CardAmount("lines", 0, "Total", "amount", value, "USD")])
    return Preview(card, "token")


READ = Contract("planted_answer", "core", "read", "A made-up read.", Order, run=planted_read, amounts=("due", "paid"))
WRITE = WriteContract("planted_card", "core", "write", "A made-up write.", Order, preview=planted_preview,
                      commit=lambda ctx, inp, key: Result("Nothing."), read_set=lambda ctx, inp: [],
                      moves_money=False)

# A write whose card is right and whose outcome stands out of the order of its text.
WRITE_OUT = WriteContract("planted_outcome_card", "core", "write", "A made-up write with a wrong outcome.", Order,
                          preview=planted_preview, commit=planted_outcome, read_set=lambda ctx, inp: [],
                          amounts=("due", "paid"), moves_money=False)

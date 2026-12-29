"""Which tax a sale line takes, worked out in tax.compute: the order of the first that speaks, the form of the place,
the other form stored in the pair, a held tax that is off or ended, and the rate of the document's day.

The shop: a candle at 14.40 with 20% in the price, held with its other form on top; jam at 4.00 at 0%; a bottle at
12.00 with 20% in the price and a levy of 0.10 a piece on top; a wick that holds nothing yet. Two families have the
same percent ("VAT" and "Low"), each with a form in the price and a form on top.
"""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import models
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_tax.compute import ComputeIn, compute_fn
from tests.pos.scenarios import Counter

TAXES = (("VAT in", "20", True), ("VAT on", "20", False), ("Low in", "20", True), ("Low on", "20", False),
         ("Mid in", "20", True), ("Zero", "0", False))
ITEMS = (("Candle", "14.40"), ("Jam", "4.00"), ("Bottle", "12.00"), ("Wick", "3.60"), ("Soap", "6.00"),
         ("Lamp", "30.00"))
PAIR = [{"tax": "VAT in", "other_form": "VAT on"}]


def shop(engine, *, normal=None) -> Counter:
    """The shop books; the normal tax of the books when `normal` names one ([] is "no tax")."""
    c = Counter(engine).start(setup=False, opened=False)
    for name, rate, included in TAXES:
        c.play("add_tax_rate", name=name, kind="sale", rate=rate, price_included=included)
    c.play("add_tax_rate", name="Levy", kind="sale", fixed="0.10")
    for name, price in ITEMS:
        c.play("add_item", name=name, price=price)
    hold(c, ["Candle"], PAIR)
    hold(c, ["Jam"], [{"tax": "Zero"}])
    hold(c, ["Bottle"], [{"tax": "VAT in"}, {"tax": "Levy"}])
    if normal is not None:
        set_normal(c, normal)
    return c


def hold(c: Counter, items, taxes, *, inside=True) -> None:
    fields = {"taxes": taxes} if taxes else {"no_tax": True}
    out = c.act("set_item_tax", items=items, price_includes_tax=inside, **fields)
    assert out["kind"] == "card", out
    c.approve(out)


def set_normal(c: Counter, taxes) -> None:
    fields = {"taxes": [{"tax": t} for t in taxes]} if taxes else {"no_tax": True}
    out = c.act("set_item_tax", normal_tax=True, **fields)
    assert out["kind"] == "card", out
    c.approve(out)


def today(engine):
    with engine.connect() as conn:
        return company_ctx(conn).today


def tax(engine, lines, *, place="invoice", day=None, **doc) -> dict:
    """tax.compute for an invoice of these lines; each line names its item by name."""
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        ids = dict(conn.execute(select(models.item.c.name, models.item.c.id).where(
            models.item.c.company_id == ctx.company_id)).all())
        out_lines = []
        for n, ln in enumerate(lines, 1):
            ln = dict(ln)
            item = ln.pop("item", None)
            qty = ln.pop("qty", "1")
            rate = ln.get("rate")
            net = ln.pop("net", None) or str(Decimal(rate) * Decimal(qty))
            out_lines.append({"line": n, "net": net, "quantity": qty, "item_id": ids.get(item), **ln})
        payload = {"document": "invoice", "date": (day or ctx.today).isoformat(), "place": place,
                   "lines": out_lines, **doc}
        return compute_fn(ctx, ComputeIn.model_validate(payload))


def one(out) -> tuple:
    """(tax names, tax, total) of a one-line answer."""
    taxes = out["lines"][0]["taxes"]
    return ([t["tax"] for t in taxes], str(sum((Decimal(t["amount"]) for t in taxes), Decimal("0.00"))),
            out["total"])


def codes(words) -> list[str]:
    return [w["code"] for w in words]


def refusal(engine, lines, **doc) -> Refusal:
    with pytest.raises(Refusal) as refused:
        tax(engine, lines, **doc)
    return refused.value


# (5) the first that speaks: exempt customer; the words, "no tax" too; the web shop; the item; the place; nothing

def test_the_first_that_speaks_gives_the_tax(engine):
    c = shop(engine)
    c.play("add_customer", name="Bob")
    c.play("set_customer_tax_exempt", customer="Bob", exempt=True)
    with engine.connect() as conn:
        bob = conn.scalar(select(models.party.c.id).where(models.party.c.name == "Bob"))

    def row(lines, place="invoice", **doc):
        out = tax(engine, lines, place=place, **doc)
        ln = out["lines"][0]
        return (ln["source"], [t["tax"] for t in ln["taxes"]], out["total"], codes(ln["ask"] + out["ask"]),
                codes(ln["tell"] + out["tell"]))

    jam = {"item": "Jam", "rate": "4.00", "price_from": "own"}
    candle = {"item": "Candle", "rate": "14.40", "price_from": "own"}
    wick = {"item": "Wick", "rate": "3.60", "price_from": "own"}
    # nothing holds a tax for the wick and the books have no normal tax yet: nothing speaks, so the invoice asks
    assert row([wick]) == ("missing", [], "3.60", ["no_tax_on_invoice"], [])
    set_normal(c, ["VAT on"])
    table = [
        # (lines, place, document fields) -> (source, taxes, total, asks, tells)
        ([{**jam, "taxes": ["VAT on"]}], "invoice", {"customer_id": bob},
         ("exempt", [], "4.00", ["exempt_named"], [])),
        ([candle], "invoice", {"customer_id": bob}, ("exempt", [], "14.40", [], [])),
        ([{**jam, "taxes": ["VAT on"]}], "invoice", {}, ("said", ["VAT on"], "4.80", [], ["not_items_tax"])),
        ([{**candle, "no_tax": True}], "invoice", {}, ("no_tax", [], "14.40", ["no_tax_on_invoice"], [])),
        ([{**candle, "no_tax": True}], "till", {"place_taxes": ["VAT in"]},
         ("no_tax", [], "14.40", [], ["no_tax_named"])),
        ([{**jam, "taxes": ["VAT in"]}], "shop", {}, ("shop", ["VAT in"], "4.00", [], ["not_items_tax"])),
        ([{**candle, "no_tax": True}], "shop", {}, ("shop", [], "14.40", [], ["shop_none"])),
        ([jam], "invoice", {}, ("item", ["Zero"], "4.00", [], [])),
        ([jam], "till", {"place_taxes": ["VAT in"]}, ("item", ["Zero"], "4.00", [], [])),
        ([wick], "till", {"place_taxes": ["VAT in"]}, ("till", ["VAT in"], "3.60", [], ["till_tax"])),
        ([wick], "invoice", {}, ("books", ["VAT on"], "4.32", [], ["books_tax"])),
    ]
    for lines, place, doc, want in table:
        assert row(lines, place, **doc) == want, (lines, place, doc)
    # the words, as the answer says them
    out = tax(engine, [{**jam, "taxes": ["VAT on"]}], customer_id=bob)
    assert out["lines"][0]["ask"][0]["text"] == "Bob is exempt: VAT on left out. To charge it, clear the exemption first."
    out = tax(engine, [{**jam, "taxes": ["VAT on"]}])
    assert out["lines"][0]["tell"][0]["text"] == "VAT on on Jam, as named. Jam holds Zero."
    out = tax(engine, [wick], place="till", place_taxes=["VAT in"])
    assert out["lines"][0]["tell"][0]["text"] == "Wick has no tax of its own, so it took the till's VAT in."
    out = tax(engine, [wick])
    assert out["lines"][0]["tell"][0]["text"] == "Wick took the normal tax of the books, VAT on."
    out = tax(engine, [{**candle, "no_tax": True}], place="shop")
    assert out["lines"][0]["tell"][0]["text"] == "The web shop charged none on Candle. The item holds VAT in."
    # "no tax" for one line of an invoice that has a tax on another line is told, not asked
    out = tax(engine, [{**candle, "no_tax": True}, jam])
    assert (out["ask"], out["lines"][0]["ask"]) == ([], [])
    assert out["lines"][0]["tell"][0]["text"] == "No tax on Candle, as named. It holds VAT in."
    # a line that misses its tax beside a taxed line asks with its own words
    c.approve(c.act("set_item_tax", normal_tax=True, clear=True))
    out = tax(engine, [jam, wick])
    assert out["ask"] == [] and out["lines"][1]["ask"][0]["text"] == \
        "No tax on Wick (line 2). If tax is due, name it and ask for a new card."
    # the normal tax "no tax" counts as set: told, not asked
    set_normal(c, [])
    assert row([wick]) == ("books", [], "3.60", [], ["books_none"])


def test_no_item_tax_and_no_normal_tax_give_every_figure_as_before(engine):
    c = Counter(engine).start(setup=False, opened=False)
    for name, rate, included in TAXES:
        c.play("add_tax_rate", name=name, kind="sale", rate=rate, price_included=included)
    c.play("add_item", name="Candle", price="14.40")
    lines = [{"item": "Candle", "rate": "14.40", "qty": "3", "taxes": ["VAT in"]},
             {"item": "Candle", "rate": "9.00", "qty": "5", "price_from": "said"},
             {"item": "Candle", "rate": "14.40", "taxes": ["VAT on", "Zero"]}]
    before = tax(engine, lines, place=None)
    for place in ("invoice", "shop"):
        now = tax(engine, lines, place=place)
        figures = [(ln["base"], ln["taxes"]) for ln in now["lines"]]
        assert figures == [(ln["base"], ln["taxes"]) for ln in before["lines"]]
        assert (now["untaxed"], now["by_tax"], now["total"]) == (before["untaxed"], before["by_tax"], before["total"])
    till = tax(engine, [{"item": "Candle", "rate": "14.40", "price_from": "own"}], place="till",
               place_taxes=["VAT in"])
    named = tax(engine, [{"item": "Candle", "rate": "14.40", "taxes": ["VAT in"]}], place=None)
    assert (till["lines"][0]["taxes"], till["total"]) == (named["lines"][0]["taxes"], named["total"])


# (6) the form: an own price keeps the held form; each other price takes the form of the place

def test_the_form_comes_from_the_own_price_or_the_place(engine):
    c = shop(engine, normal=["VAT on"])
    candle = {"item": "Candle"}
    # the own price, not sent and sent: VAT in the price
    assert one(tax(engine, [{**candle, "rate": "14.40", "qty": "10", "price_from": "own"}])) == \
        (["VAT in"], "24.00", "144.00")
    sent = tax(engine, [{**candle, "rate": "14.40", "qty": "10", "price_from": "said"}])
    assert one(sent) == (["VAT in"], "24.00", "144.00")
    assert sent["lines"][0]["tell"] == [{"code": "own_price", "figures": ["14.40", "24.00"],
                                         "text": "Candle: 14.40 is the item's own price, so VAT in is in it "
                                                 "(24.00 on this line)."}]
    # a said trade price takes the normal tax's form: on top
    assert one(tax(engine, [{**candle, "rate": "9.00", "qty": "5", "price_from": "said"}])) == \
        (["VAT on"], "9.00", "54.00")
    # never compared: a price from the customer's list, and a rate in another money
    assert one(tax(engine, [{**candle, "rate": "14.40", "price_from": "listed"}])) == (["VAT on"], "2.88", "17.28")
    foreign = tax(engine, [{**candle, "rate": "14.40", "price_from": "said"}], currency="EUR")
    assert one(foreign) == (["VAT on"], "2.88", "17.28") and foreign["lines"][0]["tell"] == []
    # an order and a quote keep the rate: the own price is the own price, another rate grows and says it
    for kept_from in ("order", "quote"):
        assert one(tax(engine, [{**candle, "rate": "14.40", "qty": "10", "price_from": "kept"}],
                       kept_from=kept_from)) == (["VAT in"], "24.00", "144.00")
        grown = tax(engine, [{**candle, "rate": "9.00", "qty": "5", "price_from": "kept"}], kept_from=kept_from)
        assert one(grown) == (["VAT on"], "9.00", "54.00")
        assert grown["tell"] == [{"code": "more_than_kept", "figures": ["45.00", "54.00"],
                                  "text": f"The {kept_from} said 45.00. With VAT on on top this invoice is 54.00."}]
    # a fixed amount keeps its form: VAT in the price at the till, the levy on top; on an invoice VAT goes on top
    assert one(tax(engine, [{"item": "Bottle", "rate": "12.00", "qty": "2", "price_from": "own"}], place="till",
                   place_taxes=["VAT in"])) == (["Levy", "VAT in"], "4.20", "24.20")
    assert one(tax(engine, [{"item": "Bottle", "rate": "10.00", "qty": "2", "price_from": "said"}])) == \
        (["Levy", "VAT on"], "4.20", "24.20")
    # a till that lists both forms: the item's form that is in the till's list
    hold(c, ["Lamp"], [{"tax": "VAT on"}], inside=False)
    assert one(tax(engine, [{"item": "Lamp", "rate": "30.00", "price_from": "own"}], place="till",
                   place_taxes=["VAT in", "Levy"])) == (["VAT in"], "5.00", "30.00")
    # no form from the place: the held form in the price is a guess, and it asks, also when the normal tax is no tax
    set_normal(c, [])
    for clear_after in (True, False):
        guessed = tax(engine, [{**candle, "rate": "3.30", "qty": "12", "price_from": "said"}])
        assert one(guessed) == (["VAT in"], "6.60", "39.60")
        assert guessed["lines"][0]["ask"] == [{
            "code": "form_guessed", "figures": ["39.60", "6.60"],
            "text": "VAT in is taken as in the price 39.60 (Candle): 6.60. If it comes on top, name that tax. To end "
                    "this question, set the normal tax with set_item_tax."}]
        if clear_after:
            c.approve(c.act("set_item_tax", normal_tax=True, clear=True))


# (7) the same percent in two families: the other form is the stored one, never one found by its percent

def test_the_other_form_is_the_stored_one_of_the_pair(engine):
    c = shop(engine, normal=["Low on"])
    hold(c, ["Soap"], [{"tax": "Low in", "other_form": "Low on"}])
    hold(c, ["Wick"], [{"tax": "Mid in"}])
    said = {"rate": "10.00", "price_from": "said"}
    assert one(tax(engine, [{"item": "Candle", **said}])) == (["VAT on"], "2.00", "12.00")
    assert one(tax(engine, [{"item": "Soap", **said}])) == (["Low on"], "2.00", "12.00")
    assert one(tax(engine, [{"item": "Candle", **said}], place="till", place_taxes=["Low on"])) == \
        (["VAT on"], "2.00", "12.00")
    # a held tax without a stored other form, where the place wants prices on top: refused with the names
    for doc in ({}, {"place": "till", "place_taxes": ["VAT on"]}):
        refused = refusal(engine, [{"item": "Wick", **said}], **doc)
        where = "this till has prices" if doc else "the normal tax of these books has prices"
        assert (refused.code, refused.message) == (
            "item_tax_form", f"Wick holds Mid in (in the price), and {where} with the tax on top. Name the other "
                             "form with set_item_tax.")


# (8) a held tax that is off or has ended refuses; the rate is the one of the document's day

def test_a_held_tax_off_or_ended_refuses_and_the_rate_is_of_the_day(engine):
    c = shop(engine, normal=["VAT on"])
    now = today(engine)
    later, last = now + timedelta(days=10), now + timedelta(days=20)
    own = {"item": "Candle", "rate": "14.40", "price_from": "own"}
    trade = {"item": "Candle", "rate": "9.00", "price_from": "said"}
    # a new rate for both forms from a later day
    c.play("change_tax_rate", tax="VAT in", rate="25", start=later.isoformat())
    assert one(tax(engine, [own])) == (["VAT in"], "2.40", "14.40")
    assert one(tax(engine, [own], day=later)) == (["VAT in"], "2.88", "14.40")
    assert one(tax(engine, [trade], day=later)) == (["VAT on"], "2.25", "11.25")
    # one form alone gets another rate: two rates on that day ask
    c.play("change_tax_rate", tax="VAT on", rate="30", start=last.isoformat(), only_this_one=True)
    two = tax(engine, [own], day=last)
    assert one(two) == (["VAT in"], "2.88", "14.40")
    assert two["lines"][0]["ask"] == [{
        "code": "two_rates", "figures": [],
        "text": "VAT in is 25% on this day, and VAT on is 30%. One of them is old. Correct it with change_tax_rate."}]
    # a document older than the item's tax says when it was set
    before = tax(engine, [{"item": "Jam", "rate": "4.00", "price_from": "own"}], day=now - timedelta(days=3))
    assert before["lines"][0]["tell"][0]["text"] == \
        f"Jam: Zero, set on {now:%d %b %Y}, after the day of this invoice."
    # an ended tax: refused after its end, never "no tax"
    jam = {"item": "Jam", "rate": "4.00", "price_from": "own"}
    end = now + timedelta(days=5)
    c.play("change_tax_rate", tax="Zero", end=end.isoformat())
    assert one(tax(engine, [jam], day=end)) == (["Zero"], "0.00", "4.00")
    refused = refusal(engine, [jam], day=end + timedelta(days=1))
    assert (refused.code, refused.message) == (
        "item_tax_unusable", f"Jam holds Zero, which ended on {end:%d %b %Y}. Give the item another tax, or name the "
                             "tax for this line.")
    # a tax that is off: refused, and a tax named for the line still goes
    c.play("change_tax_rate", tax="Zero", active=False)
    refused = refusal(engine, [jam])
    assert (refused.code, refused.message) == (
        "item_tax_unusable", "Jam holds Zero, which is switched off. Give the item another tax, or name the tax for "
                             "this line.")
    assert one(tax(engine, [{**jam, "taxes": ["VAT in"]}])) == (["VAT in"], "0.67", "4.00")
    # the other form of a pair is off: a said price on an invoice needs it, so it refuses with both names
    c.play("change_tax_rate", tax="VAT on", active=False)
    refused = refusal(engine, [trade])
    assert (refused.code, refused.message) == (
        "item_tax_unusable", "Candle holds VAT in. Its other form VAT on is switched off. Give the item another tax, "
                             "or name the tax for this line.")

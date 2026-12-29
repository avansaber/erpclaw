"""The tax of an invoice line comes from its item or from the normal tax of the books, and each doubt is heard: it asks
for the owner's Yes, also within a posting limit, or it stands in the answer of the action.

Stark Manufacturing in USD, posting limit 500.00: Steel Beam at 50.00, Copper Wire at 28.00 and Consulting at 150.00.
"VAT" is 10% on top, "VAT in" is 10% in the price (a pair with "VAT" on the beam), "Zero" is 0%.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_sales import tables as sales_t

from tests.sales_stock.test_bill_delivered_order import (ACME, _approve, _card, _post, _warnings,
                                                         books)  # noqa: F401 (the books fixture)
from tests.sales_stock.test_second_issue_asks import _limit, _within

D = Decimal
NO_TAX = "This invoice adds no tax. If tax is due, name it and ask for a new card."


def _taxes(eng, owner, *names: str) -> None:
    kinds = {"VAT": {"rate": "10"}, "VAT in": {"rate": "10", "price_included": True}, "Zero": {"rate": "0"}}
    for name in names:
        _post(eng, owner, "add_tax_rate", {"name": name, "kind": "sale", **kinds[name]})


def _hold(eng, owner, items: list[str] | None = None, taxes: list[str] | None = None, **more) -> None:
    """The tax that items hold ("no tax" when `taxes` is empty); no items: the normal tax of the books."""
    fields = {"items": items} if items else {"normal_tax": True}
    # "VAT in/VAT": the tax in the price with its other form on top, a pair
    fields |= {"taxes": [dict(zip(("tax", "other_form"), t.split("/"))) for t in taxes]} if taxes else {"no_tax": True}
    _post(eng, owner, "set_item_tax", {**fields, **more})


def _lines(*lines) -> list[dict]:
    return [{"item": item, "quantity": qty, **more} for item, qty, more in lines]


def _invoice(*lines, **more) -> dict:
    return {"customer": ACME, "items": _lines(*lines), **more}


def _ask(eng, owner, fields: dict) -> list[str]:
    """The invoice asks, also within the limit: the card's warnings, nothing posted."""
    out = door.act(eng, "create_invoice", dict(fields), owner)
    assert out["kind"] == "card", out
    assert _invoice_count(eng) == 0
    return _warnings(out)


def _invoice_count(eng) -> int:
    with eng.connect() as conn:
        return len(conn.execute(select(sales_t.invoice.c.id)).all())


def _tax_of(eng, number: str) -> Decimal:
    with eng.connect() as conn:
        inv = conn.execute(select(sales_t.invoice.c.total, sales_t.invoice.c.id).where(
            sales_t.invoice.c.number == number)).one()
        lines = conn.execute(select(sales_t.invoice_line.c.amount).where(
            sales_t.invoice_line.c.invoice_id == inv.id)).scalars().all()
    return D(inv.total) - sum((D(a) for a in lines), D(0))


# ---------------------------------------------------------------- the words that ask

def test_an_invoice_without_any_tax_in_books_with_a_sales_tax_asks_within_the_limit(books):
    eng, owner = books
    _taxes(eng, owner, "VAT")
    _limit(eng, owner)
    assert _ask(eng, owner, _invoice(("Steel Beam", 1, {}))) == [NO_TAX]
    card = _card(eng, owner, "create_invoice", _invoice(("Steel Beam", 1, {})))
    assert ["Tax", "No tax on any line."] in [[r["label"], r["value"]] for r in card["rows"]]
    assert ["No tax", "Steel Beam: no tax is set. Give all items that have no tax yet a tax, or 'no tax', with "
                      "set_item_tax."] in [[r["label"], r["value"]] for r in card["rows"]]


def test_one_line_that_misses_its_tax_asks_within_the_limit_and_names_the_lasting_way(books):
    eng, owner = books
    _taxes(eng, owner, "VAT")
    _hold(eng, owner, ["Steel Beam"], ["VAT"])
    _limit(eng, owner)
    fields = _invoice(("Steel Beam", 1, {}), ("Copper Wire", 1, {}))
    assert _ask(eng, owner, fields) == ["No tax on Copper Wire (line 2). If tax is due, name it and ask for a new "
                                        "card."]
    rows = [[r["label"], r["value"]] for r in _card(eng, owner, "create_invoice", fields)["rows"]]
    assert ["No tax", "Copper Wire: no tax is set. Give all items that have no tax yet a tax, or 'no tax', with "
                      "set_item_tax."] in rows
    assert ["Item", "1 x Steel Beam @ 50.00 = 50.00 plus VAT 5.00"] in rows


def test_a_form_that_is_guessed_asks_within_the_limit(books):
    eng, owner = books
    _taxes(eng, owner, "VAT", "VAT in")
    _hold(eng, owner, ["Steel Beam"], ["VAT in/VAT"], price_includes_tax=True)
    # a price that is not the item's own: nothing says if the tax is in it, so the in-the-price form is a guess
    out = _ask(eng, owner, _invoice(("Steel Beam", 2, {"rate": "60.00"})))
    assert out == ["VAT in is taken as in the price 120.00 (Steel Beam): 10.91. If it comes on top, name that "
                   "tax. To end this question, set the normal tax with set_item_tax."]


def test_two_forms_with_two_rates_ask_within_the_limit(books, monkeypatch):
    eng, owner = books
    _taxes(eng, owner, "VAT", "VAT in")
    _hold(eng, owner, ["Steel Beam"], ["VAT in/VAT"], price_includes_tax=True)
    _post(eng, owner, "change_tax_rate", {"tax": "VAT", "rate": "12", "start": "2026-11-20", "only_this_one": True})
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-20")
    _limit(eng, owner)
    assert _ask(eng, owner, _invoice(("Steel Beam", 1, {}))) == [
        "VAT in is 10% on this day, and VAT is 12%. One of them is old. Correct it with change_tax_rate."]


def test_an_exempt_customer_with_a_tax_named_asks_within_the_limit(books):
    eng, owner = books
    _taxes(eng, owner, "VAT")
    _post(eng, owner, "set_customer_tax_exempt", {"customer": ACME, "exempt": True})
    _limit(eng, owner)
    assert _ask(eng, owner, _invoice(("Steel Beam", 1, {"taxes": ["VAT"]}))) == [
        f"{ACME} is exempt: VAT left out. To charge it, clear the exemption first."]


# ---------------------------------------------------------------- the words that are told

def test_the_normal_tax_of_the_books_is_taken_and_told_within_the_limit(books):
    eng, owner = books
    _taxes(eng, owner, "VAT")
    _hold(eng, owner, ["Steel Beam"], ["VAT"])
    _hold(eng, owner, None, ["VAT"])
    _limit(eng, owner)
    out = _within(eng, owner, "create_invoice", _invoice(("Steel Beam", 1, {}), ("Copper Wire", 1, {})))
    assert out["data"]["total"] == "85.80"
    assert "Copper Wire took the normal tax of the books, VAT." in out["text"]
    assert out["data"]["tax_notes"] == ["Copper Wire took the normal tax of the books, VAT."]


def test_a_rate_that_is_the_own_price_is_told_within_the_limit(books):
    eng, owner = books
    _taxes(eng, owner, "VAT", "VAT in")
    _hold(eng, owner, ["Steel Beam"], ["VAT in/VAT"], price_includes_tax=True)
    _hold(eng, owner, None, ["VAT"])
    _limit(eng, owner)
    out = _within(eng, owner, "create_invoice", _invoice(("Steel Beam", 2, {"rate": "50.00"})))
    assert out["data"]["total"] == "100.00"  # the tax is in the price
    assert "Steel Beam: 50.00 is the item's own price, so VAT in is in it (9.09 on this line)." in out["text"]
    assert {a["value"] for a in out["amounts"]} >= {"100.00", "9.09"}


def test_an_order_that_grows_with_a_tax_on_top_is_told_within_the_limit(books):
    eng, owner = books
    _taxes(eng, owner, "VAT")
    _hold(eng, owner, ["Steel Beam"], ["VAT"])
    number = _post(eng, owner, "create_sales_order",
                   {"customer": ACME, "items": [{"item": "Steel Beam", "quantity": 4}]})["data"]["number"]
    _post(eng, owner, "deliver_order", {"order": number})
    _limit(eng, owner)
    out = _within(eng, owner, "create_invoice", {"customer": ACME, "order": number})
    assert out["data"]["total"] == "220.00"
    assert "The order said 200.00. With VAT on top this invoice is 220.00." in out["text"]


def test_a_tax_that_the_item_took_after_the_day_of_the_invoice_is_told(books, monkeypatch):
    eng, owner = books
    _taxes(eng, owner, "VAT", "Zero")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-25")
    _hold(eng, owner, ["Steel Beam"], ["Zero"])
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-20")
    _hold(eng, owner, None, ["VAT"])
    _limit(eng, owner)
    out = _within(eng, owner, "create_invoice", _invoice(("Steel Beam", 1, {})))
    assert "Steel Beam: Zero, set on 25 Nov 2026, after the day of this invoice." in out["text"]
    assert out["data"]["total"] == "50.00"


def test_a_named_tax_that_is_not_the_items_tax_and_no_tax_for_one_line_are_told(books):
    eng, owner = books
    _taxes(eng, owner, "VAT", "Zero")
    _hold(eng, owner, ["Steel Beam"], ["Zero"])
    _hold(eng, owner, ["Copper Wire"], ["VAT"])
    _limit(eng, owner)
    out = _within(eng, owner, "create_invoice", _invoice(("Steel Beam", 1, {"taxes": ["VAT"]}),
                                                         ("Copper Wire", 1, {"no_tax": True})))
    assert out["data"]["total"] == "83.00"  # VAT 5.00 on the beam, none on the wire
    assert "VAT on Steel Beam, as named. Steel Beam holds Zero." in out["text"]
    assert "No tax on Copper Wire, as named. It holds VAT." in out["text"]


def test_a_tax_at_zero_stays_on_the_card_as_a_row_with_its_source(books):
    eng, owner = books
    _taxes(eng, owner, "VAT", "Zero")
    _hold(eng, owner, ["Steel Beam"], ["VAT"])
    _hold(eng, owner, ["Copper Wire"], ["Zero"])
    _hold(eng, owner, ["Consulting"], [])
    card = _card(eng, owner, "create_invoice", _invoice(("Steel Beam", 1, {}), ("Copper Wire", 1, {}),
                                                        ("Consulting", 1, {})))
    rows = [[r["label"], r["value"]] for r in card["rows"]]
    assert ["Tax", "Zero on 28.00 = 0.00"] in rows
    assert ["Tax", "VAT on 50.00 = 5.00"] in rows
    assert ["Tax source", "Zero, from the item: Copper Wire"] in rows
    assert ["No tax", "Consulting (the item holds no tax)"] in rows
    posted = _approve(eng, owner, card)
    assert posted["data"]["total"] == "233.00"


def test_books_without_a_sales_tax_have_no_word(books):
    eng, owner = books
    _limit(eng, owner)
    out = _within(eng, owner, "create_invoice", _invoice(("Steel Beam", 1, {}), ("Copper Wire", 1, {})))
    assert out["data"]["total"] == "78.00"
    assert "tax_notes" not in out["data"]
    assert "tax" not in out["text"]
    card = _card(eng, owner, "create_invoice", _invoice(("Consulting", 4, {})))  # above the limit: a card
    assert _warnings(card) == []
    assert [r["label"] for r in card["rows"] if r["label"] in ("No tax", "Tax note", "Tax source")] == []


# ---------------------------------------------------------------- drafts

def _draft(eng, owner, *lines) -> str:
    out = door.act(eng, "create_invoice", {**_invoice(*lines), "submit": False}, owner)
    out = _approve(eng, owner, out) if out["kind"] == "card" else out
    return out["data"]["number"]


def test_a_draft_made_before_the_books_had_a_tax_asks_when_it_is_submitted(books):
    eng, owner = books
    number = _draft(eng, owner, ("Steel Beam", 1, {}))
    _taxes(eng, owner, "VAT")
    _limit(eng, owner)
    card = _card(eng, owner, "submit_invoice", {"invoice": number})
    assert _warnings(card) == [NO_TAX]
    assert _approve(eng, owner, card)["data"]["total"] == "50.00"  # the stored rows stay: it posts as it was


def test_a_draft_is_told_that_its_item_took_its_tax_after_the_draft_and_that_it_holds_another(books, monkeypatch):
    eng, owner = books
    _taxes(eng, owner, "VAT", "Zero")
    number = _draft(eng, owner, ("Steel Beam", 1, {"taxes": ["VAT"]}))
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-25")
    _hold(eng, owner, ["Steel Beam"], ["Zero"])
    _limit(eng, owner)
    out = _within(eng, owner, "submit_invoice", {"invoice": number})
    assert out["data"]["total"] == "55.00"  # VAT as stored
    assert "VAT on Steel Beam, as named. Steel Beam holds Zero." in out["text"]
    assert "Steel Beam: Zero, set on 25 Nov 2026, after the day of this invoice." in out["text"]


def test_a_draft_with_a_tax_asks_when_its_customer_is_exempt_now(books):
    eng, owner = books
    _taxes(eng, owner, "VAT")
    number = _draft(eng, owner, ("Steel Beam", 2, {"taxes": ["VAT"]}))
    _post(eng, owner, "set_customer_tax_exempt", {"customer": ACME, "exempt": True})
    _limit(eng, owner)
    card = _card(eng, owner, "submit_invoice", {"invoice": number})
    assert _warnings(card) == [f"{ACME} is exempt now, and this draft charges VAT 10.00. To leave it out, cancel "
                               "the draft and make a new invoice."]
    assert _approve(eng, owner, card)["data"]["total"] == "110.00"  # the stored tax stays: it posts as it was


def test_a_draft_that_took_the_normal_tax_of_the_books_says_so_when_it_is_submitted(books):
    eng, owner = books
    _taxes(eng, owner, "VAT")
    _hold(eng, owner, None, ["VAT"])
    number = _draft(eng, owner, ("Copper Wire", 1, {}))
    _limit(eng, owner)
    out = _within(eng, owner, "submit_invoice", {"invoice": number})
    assert out["data"]["total"] == "30.80"
    assert "Copper Wire took the normal tax of the books, VAT." in out["text"]
    assert out["data"]["tax_notes"] == ["Copper Wire took the normal tax of the books, VAT."]


def test_a_draft_with_a_tax_of_no_tax_in_the_books_says_so_when_it_is_submitted(books):
    eng, owner = books
    _taxes(eng, owner, "VAT")
    _hold(eng, owner, None, [])  # the normal tax of these books is "no tax"
    number = _draft(eng, owner, ("Copper Wire", 1, {}))
    _limit(eng, owner)
    out = _within(eng, owner, "submit_invoice", {"invoice": number})
    assert out["data"]["total"] == "28.00"
    assert "Copper Wire has no tax: that is the normal tax of these books." in out["text"]


def test_a_draft_that_names_one_form_of_a_tax_asks_when_the_two_forms_have_two_rates_now(books, monkeypatch):
    eng, owner = books
    _taxes(eng, owner, "VAT", "VAT in")
    _post(eng, owner, "change_tax_rate", {"tax": "VAT", "rate": "12", "start": "2026-11-20", "only_this_one": True})
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-20")
    number = _draft(eng, owner, ("Steel Beam", 1, {"taxes": ["VAT"]}))  # no pair is known yet: it is made as named
    _hold(eng, owner, ["Steel Beam"], ["VAT in/VAT"], price_includes_tax=True)
    _limit(eng, owner)
    card = _card(eng, owner, "submit_invoice", {"invoice": number})
    assert _warnings(card) == ["VAT is 12% on this day, and VAT in is 10%. One of them is old. Correct it with "
                               "change_tax_rate."]


def test_a_draft_without_a_tax_whose_item_took_a_tax_later_asks_and_tells_when_it_is_submitted(books, monkeypatch):
    eng, owner = books
    _taxes(eng, owner, "VAT")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-20")
    number = _draft(eng, owner, ("Steel Beam", 1, {}))
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-25")
    _hold(eng, owner, ["Steel Beam"], ["VAT"])
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-26")
    _limit(eng, owner)
    card = _card(eng, owner, "submit_invoice", {"invoice": number})
    assert _warnings(card) == [NO_TAX]
    out = _approve(eng, owner, card)
    assert out["data"]["total"] == "50.00"
    assert "Steel Beam: VAT, set on 25 Nov 2026, after the day of this invoice." in out["text"]
    # the draft has no tax and posts none: no word of a tax that is charged, and no figure of one
    assert "comes on top" not in out["text"] and "(5.00)" not in out["text"]
    assert "5.00" not in {a["value"] for a in out["amounts"]}


def test_a_draft_line_with_no_tax_is_not_told_the_normal_tax_that_the_books_have_now(books):
    eng, owner = books
    _taxes(eng, owner, "VAT")
    _hold(eng, owner, None, [])  # the normal tax of the books is "no tax"
    number = _draft(eng, owner, ("Copper Wire", 1, {}))
    _hold(eng, owner, None, ["VAT"])  # and now it is VAT
    _limit(eng, owner)
    card = _card(eng, owner, "submit_invoice", {"invoice": number})
    assert _warnings(card) == [NO_TAX]  # the line has no tax, and the books would give it one: asked
    out = _approve(eng, owner, card)
    assert out["data"]["total"] == "28.00"  # no tax is stored, and none posts
    assert "normal tax" not in out["text"] and "VAT" not in out["text"]


def test_a_draft_line_with_no_tax_is_not_told_an_own_price_that_has_a_tax_in_it(books):
    eng, owner = books
    _taxes(eng, owner, "VAT", "VAT in")
    number = _draft(eng, owner, ("Steel Beam", 1, {}))  # no tax in the books yet: the draft keeps none
    _hold(eng, owner, ["Steel Beam"], ["VAT in/VAT"], price_includes_tax=True)
    _limit(eng, owner)
    card = _card(eng, owner, "submit_invoice", {"invoice": number})
    assert _warnings(card) == [NO_TAX]  # asked, as no line has a tax
    out = _approve(eng, owner, card)
    assert out["data"]["total"] == "50.00"
    assert "own price" not in out["text"] and "(4.55)" not in out["text"]


def test_a_draft_line_with_no_tax_whose_item_holds_only_a_tax_at_zero_asks(books):
    eng, owner = books
    number = _draft(eng, owner, ("Steel Beam", 1, {}))
    _taxes(eng, owner, "VAT", "Zero")
    _hold(eng, owner, ["Steel Beam"], ["Zero"])
    _limit(eng, owner)
    card = _card(eng, owner, "submit_invoice", {"invoice": number})
    assert _warnings(card) == [NO_TAX]
    assert _approve(eng, owner, card)["data"]["total"] == "50.00"


def test_a_draft_that_took_an_own_price_with_a_tax_says_so_when_it_is_submitted(books):
    eng, owner = books
    _taxes(eng, owner, "VAT", "VAT in")
    _hold(eng, owner, ["Steel Beam"], ["VAT in/VAT"], price_includes_tax=True)
    number = _draft(eng, owner, ("Steel Beam", 2, {"rate": "50.00"}))
    _limit(eng, owner)
    out = _within(eng, owner, "submit_invoice", {"invoice": number})
    assert out["data"]["total"] == "100.00"
    assert "Steel Beam: 50.00 is the item's own price, so VAT in is in it (9.09 on this line)." in out["text"]
    assert {a["value"] for a in out["amounts"]} >= {"100.00", "9.09"}


def test_a_draft_that_took_a_guessed_form_asks_when_it_is_submitted_within_the_limit(books):
    eng, owner = books
    _taxes(eng, owner, "VAT", "VAT in")
    _hold(eng, owner, ["Steel Beam"], ["VAT in/VAT"], price_includes_tax=True)
    number = _draft(eng, owner, ("Steel Beam", 2, {"rate": "60.00"}))
    _limit(eng, owner)
    card = _card(eng, owner, "submit_invoice", {"invoice": number})
    assert _warnings(card) == ["VAT in is taken as in the price 120.00 (Steel Beam): 10.91. If it comes on top, name "
                               "that tax. To end this question, set the normal tax with set_item_tax."]
    assert _approve(eng, owner, card)["data"]["total"] == "120.00"


def test_a_draft_whose_item_tax_is_switched_off_still_asks_when_it_is_submitted(books):
    eng, owner = books
    _taxes(eng, owner, "VAT")
    number = _draft(eng, owner, ("Steel Beam", 1, {}))
    _hold(eng, owner, ["Steel Beam"], ["VAT"])
    _limit(eng, owner)
    assert _warnings(_card(eng, owner, "submit_invoice", {"invoice": number})) == [NO_TAX]
    _post(eng, owner, "change_tax_rate", {"tax": "VAT", "active": False})  # now the tax of the item is off
    card = _card(eng, owner, "submit_invoice", {"invoice": number})  # not a silent post within the limit
    assert _warnings(card) == [NO_TAX]
    assert _approve(eng, owner, card)["data"]["total"] == "50.00"


def test_a_retried_submit_gives_the_told_words_again(books):
    eng, owner = books
    _taxes(eng, owner, "VAT")
    _hold(eng, owner, None, ["VAT"])
    number = _draft(eng, owner, ("Copper Wire", 1, {}))
    card = _card(eng, owner, "submit_invoice", {"invoice": number})
    first = _approve(eng, owner, card)
    again = door.approve(eng, card["card_id"], card["digest"], owner)
    assert again["kind"] == "posted", again
    assert "Copper Wire took the normal tax of the books, VAT." in first["text"]
    assert "Copper Wire took the normal tax of the books, VAT." in again["text"]


# ---------------------------------------------------------------- credit, undo, credit again

def _credit(eng, owner, number: str, **fields) -> dict:
    return _post(eng, owner, "create_credit_note", {"invoice": number, **fields})


def test_a_credit_note_copies_the_stored_tax_after_the_item_changed_and_an_undo_gives_it_back(books):
    eng, owner = books
    _taxes(eng, owner, "VAT")
    _hold(eng, owner, ["Steel Beam"], ["VAT"])
    number = _post(eng, owner, "create_invoice", _invoice(("Steel Beam", 4, {})))["data"]["number"]
    assert _tax_of(eng, number) == D("20.00")

    _hold(eng, owner, ["Steel Beam"], [])  # the item holds no tax now: the invoice keeps what it charged
    first = _credit(eng, owner, number, items=[{"item": "Steel Beam", "quantity": 1}])
    assert first["data"]["total"] == "55.00"  # 50.00 and its 5.00 of tax, as stored
    again = _credit(eng, owner, number, items=[{"item": "Steel Beam", "quantity": 1}])
    assert again["data"]["total"] == "55.00"

    undone = _post(eng, owner, "reverse_credit_note", {"credit_note": again["data"]["number"]})
    assert undone["kind"] == "posted"
    third = _credit(eng, owner, number, items=[{"item": "Steel Beam", "quantity": 3}])
    assert third["data"]["total"] == "165.00"  # what is left to credit is 3 units, each with the tax it was charged
    assert _tax_of(eng, number) == D("20.00")

"""A blank tax name is refused wherever a tax can be named on a sales invoice: on the whole of an order's invoice, on a
line by item, on a repeating invoice and on a deposit. A blank one is never read as "no tax", so nothing posts untaxed
within a posting limit. Leaving the taxes out, null and an empty list still name none.

The books are those of the order invoice tests, with a posting limit of 500.00.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import func, select

from erpclaw_sales import tables as sales_t
from erpclaw_sales.recurring import recurring, recurring_line

from tests.sales_stock.test_bill_delivered_order import (ACME, _approve, _by_item, _card, _post, _refused, _warnings,
                                                         books)  # noqa: F401 (the books fixture)
from tests.sales_stock.test_order_invoice_tax import (_beams_of_an_order_with_wire_to_come, _bill, _books_of_the_sale,
                                                      _delivered, _nothing_posted, _rates)
from tests.sales_stock.test_second_issue_asks import _limit, _within

D = Decimal
BLANK = "A tax name is blank. Name the tax, or leave it out."
BLANKS = [[""], ["   "], ["\t"], ["VAT", ""], [" ", "VAT"], [None], "", "  "]
IDS = ["empty", "spaces", "tab", "beside-a-name", "before-a-name", "null-in-the-list", "bare", "bare-spaces"]


def _count(eng, table) -> int:
    with eng.connect() as conn:
        return conn.execute(select(func.count()).select_from(table)).scalar_one()


def _refused_blank(eng, owner, action: str, fields: dict, field: str) -> None:
    out = _refused(eng, owner, action, fields)
    assert (out["code"], out["field"]) == ("invalid_field", field), out
    assert out["text"] == f"{field}: Value error, {BLANK}", out


def _lines(taxes, others=None) -> list[dict]:
    """Consulting with the given taxes, and a Steel Beam with its own."""
    return [{"item": "Consulting", "quantity": 1, "taxes": taxes},
            {"item": "Steel Beam", "quantity": 1, **({"taxes": others} if others else {})}]


# ---------------------------------------------------------------- an order's invoice

@pytest.mark.parametrize("names", BLANKS, ids=IDS)
def test_a_blank_tax_name_for_the_whole_of_an_orders_invoice_is_refused(books, names):
    eng, owner = books
    _rates(eng, owner, "VAT")
    number, _ = _delivered(eng, owner, Steel_Beam=4, Consulting=1)
    _limit(eng, owner)

    _refused_blank(eng, owner, "create_invoice",
                   _bill(number, taxes=names, item_taxes=[{"item": "Consulting", "taxes": ["VAT"]}]), "taxes")
    _nothing_posted(eng)


@pytest.mark.parametrize("more", [{}, {"taxes": None}, {"taxes": []}], ids=["left-out", "null", "empty-list"])
def test_an_orders_invoice_with_no_tax_named_still_takes_none(books, more):
    eng, owner = books
    _rates(eng, owner, "VAT")
    number, _ = _delivered(eng, owner, Steel_Beam=4, Consulting=1)
    _limit(eng, owner)

    # the Steel Beam takes no tax and the Consulting line takes VAT: the invoice asks, also within the limit
    card = _card(eng, owner, "create_invoice",
                 _bill(number, item_taxes=[{"item": "Consulting", "taxes": ["VAT"]}], **more))
    assert _warnings(card) == ["No tax on Steel Beam (line 1). If tax is due, name it and ask for a new card."]
    assert _approve(eng, owner, card)["data"]["total"] == "365.00"


# ---------------------------------------------------------------- an invoice by item and a sales order

@pytest.mark.parametrize("names", BLANKS, ids=IDS)
def test_a_blank_tax_name_on_a_line_of_an_invoice_by_item_is_refused(books, names):
    eng, owner = books
    _rates(eng, owner, "VAT")
    _limit(eng, owner)

    _refused_blank(eng, owner, "create_invoice",
                   {"customer": ACME, "items": _lines(names, ["VAT"])}, "items.0.taxes")
    _nothing_posted(eng)


@pytest.mark.parametrize("names", [None, []], ids=["null", "empty-list"])
def test_null_and_an_empty_list_on_a_line_still_name_no_tax(books, names):
    eng, owner = books
    _rates(eng, owner, "VAT")
    _limit(eng, owner)

    # the Consulting line names no tax and the Steel Beam line names VAT: the invoice asks, also within the limit
    card = _card(eng, owner, "create_invoice", {"customer": ACME, "items": _lines(names, ["VAT"])})
    assert _warnings(card) == ["No tax on Consulting (line 1). If tax is due, name it and ask for a new card."]
    assert _approve(eng, owner, card)["data"]["total"] == "205.00"
    assert _books_of_the_sale(eng) == {"receivable": D("205.00"), "sales": D("-200.00"), "tax": D("-5.00")}


def test_a_blank_tax_name_on_a_line_of_a_sales_order_is_refused(books):
    eng, owner = books
    _limit(eng, owner)

    _refused_blank(eng, owner, "create_sales_order", {"customer": ACME, "items": _lines([""])}, "items.0.taxes")
    assert _count(eng, sales_t.order) == 0


# ---------------------------------------------------------------- repeating invoices

def _schedule(taxes, **more) -> dict:
    return {"customer": ACME, "items": [{"item": "Consulting", "quantity": 1, "taxes": taxes}], "unit": "month",
            "start_date": "2026-11-15", **more}


@pytest.mark.parametrize("names", BLANKS, ids=IDS)
def test_a_blank_tax_name_on_a_new_repeating_invoice_is_refused(books, names):
    eng, owner = books
    _rates(eng, owner, "VAT")
    _limit(eng, owner)

    _refused_blank(eng, owner, "create_recurring_invoice", _schedule(names), "items.0.taxes")
    assert _count(eng, recurring) == 0


def test_a_blank_tax_name_in_a_change_to_a_repeating_invoice_is_refused(books):
    eng, owner = books
    _rates(eng, owner, "VAT")
    number = _post(eng, owner, "create_recurring_invoice", _schedule(["VAT"]))["data"]["number"]
    _limit(eng, owner)
    with eng.connect() as conn:
        before = conn.execute(select(recurring_line.c.taxes)).scalars().all()
    assert before and all(before)

    _refused_blank(eng, owner, "change_recurring_invoice",
                   {"recurring": number, "items": _schedule([""])["items"]}, "items.0.taxes")
    with eng.connect() as conn:  # the refused change leaves what was stored as it was (the engine stores an id)
        assert conn.execute(select(recurring_line.c.taxes)).scalars().all() == before


@pytest.mark.parametrize("names, stored", [(None, None), ([], "[]")], ids=["null", "empty-list"])
def test_a_repeating_invoice_still_takes_no_tax_for_null_or_an_empty_list(books, names, stored):
    """No tax is charged either way. An empty list says "no tax" on purpose, and the line stores that reason; a line
    that names nothing, in books where no item holds a tax, stores nothing (nobody knows why it has no tax)."""
    eng, owner = books
    _rates(eng, owner, "VAT")

    _post(eng, owner, "create_recurring_invoice", _schedule(names))
    with eng.connect() as conn:
        assert conn.execute(select(recurring_line.c.taxes)).scalars().all() == [stored]


# ---------------------------------------------------------------- a deposit on a quote

def _quoted(eng, owner) -> str:
    _post(eng, owner, "add_account", {"name": "Customer Deposits", "parent": "2000", "number": "2160"})
    return _post(eng, owner, "create_estimate", _by_item(Consulting=2))["data"]["number"]


@pytest.mark.parametrize("names", BLANKS, ids=IDS)
def test_a_blank_tax_name_on_a_deposit_is_refused(books, names):
    eng, owner = books
    _rates(eng, owner, "VAT")
    quote = _quoted(eng, owner)
    _limit(eng, owner)

    _refused_blank(eng, owner, "request_deposit",
                   {"estimate": quote, "percent": "20", "account": "2160", "taxes": names}, "taxes")
    _nothing_posted(eng)


@pytest.mark.parametrize("more", [{}, {"taxes": None}, {"taxes": []}], ids=["left-out", "null", "empty-list"])
def test_a_deposit_with_no_tax_named_still_takes_none(books, more):
    eng, owner = books
    _rates(eng, owner, "VAT")
    quote = _quoted(eng, owner)

    posted = _post(eng, owner, "request_deposit",
                   {"estimate": quote, "percent": "20", "account": "2160", **more})
    assert posted["data"]["total"] == "60.00"


# ---------------------------------------------------------------- what already waits or is stored

def test_a_waiting_card_and_a_stored_draft_made_without_tax_names_still_post(books):
    eng, owner = books
    _rates(eng, owner, "VAT")
    number = _beams_of_an_order_with_wire_to_come(eng, owner)
    waiting = _card(eng, owner, "create_invoice", _bill(number, taxes=[]))
    draft = _post(eng, owner, "create_invoice",
                  {"customer": ACME, "items": _lines([], ["VAT"]), "submit": False})["data"]["number"]

    assert _approve(eng, owner, waiting)["data"]["total"] == "200.00"
    assert _post(eng, owner, "submit_invoice", {"invoice": draft})["data"]["number"] == draft
    assert _books_of_the_sale(eng) == {"receivable": D("405.00"), "sales": D("-400.00"), "tax": D("-5.00")}

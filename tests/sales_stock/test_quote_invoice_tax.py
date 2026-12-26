"""The invoice made from a quote chooses the tax of each line as any invoice does, and counts it everywhere: the
card, the books lines, the deposits taken off, the approval amount and the posting limit.

Stark Manufacturing in USD, posting limit 500.00: Steel Beam at 50.00 holds "VAT" (10% on top), Copper Wire at 28.00
holds nothing, Consulting at 150.00 is a service. A quote carries no tax.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_sales import tables as sales_t

from tests.sales_stock.test_bill_delivered_order import (ACME, _approve, _card, _post, _rows, _warnings,
                                                         books)  # noqa: F401 (the books fixture)
from tests.sales_stock.test_invoice_item_tax import NO_TAX, _hold, _tax_of, _taxes
from tests.sales_stock.test_second_issue_asks import _limit, _quote, _within

D = Decimal


def _vat_on_beams(eng, owner) -> None:
    _taxes(eng, owner, "VAT")
    _hold(eng, owner, ["Steel Beam"], ["VAT"])


def _invoice(eng, number: str) -> dict:
    with eng.connect() as conn:
        inv = dict(conn.execute(select(sales_t.invoice).where(sales_t.invoice.c.number == number)).mappings().one())
    return inv


def test_the_invoice_of_a_quote_takes_the_tax_of_its_item(books):
    eng, owner = books
    _vat_on_beams(eng, owner)
    quote = _quote(eng, owner, **{"Steel_Beam": 2, "Copper_Wire": 1})
    card = _card(eng, owner, "convert_estimate", {"estimate": quote})
    rows = _rows(card)
    assert ["Item", "2 x Steel Beam @ 50.00 = 100.00 plus VAT 10.00"] in rows
    assert ["Tax", "VAT on 100.00 = 10.00"] in rows
    assert ["Total", "138.00 USD"] in rows
    assert [b["text"] for b in card["books"]][:3] == ["Accounts Receivable (Acme Corporation) +138.00",
                                                      "Sales +128.00", "VAT +10.00"]
    # Copper Wire holds nothing and another line has a tax: it asks, and says how to end the question
    assert _warnings(card) == ["No tax on Copper Wire (line 2). If tax is due, name it and ask for a new card."]
    posted = _approve(eng, owner, card)
    assert posted["data"]["total"] == "138.00"
    assert _tax_of(eng, posted["data"]["number"]) == D("10.00")


def _consulting_quote(eng, owner, rate: str) -> str:
    return _post(eng, owner, "create_estimate", {"customer": ACME, "items": [
        {"item": "Consulting", "quantity": 1, "rate": rate}]})["data"]["number"]


def test_the_posting_limit_counts_the_tax_of_a_quotes_invoice(books):
    eng, owner = books
    _taxes(eng, owner, "VAT")
    _hold(eng, owner, ["Consulting"], ["VAT"])
    _limit(eng, owner)
    within = _consulting_quote(eng, owner, "450.00")  # 45.00 of tax: 495.00, below the limit
    out = _within(eng, owner, "convert_estimate", {"estimate": within})
    assert out["data"]["total"] == "495.00"
    over = _consulting_quote(eng, owner, "500.00")  # 500.00 before tax, 550.00 with it: above the limit
    card = door.act(eng, "convert_estimate", {"estimate": over}, owner)
    assert card["kind"] == "card", card
    assert ["Total", "550.00 USD"] in _rows(card)
    assert _approve(eng, owner, card)["data"]["total"] == "550.00"


def test_no_tax_for_the_invoice_of_a_quote(books):
    eng, owner = books
    _vat_on_beams(eng, owner)
    _limit(eng, owner)
    quote = _quote(eng, owner, Steel_Beam=2)
    # "no tax" said for an item that holds a tax: the owner is asked, and nothing is added
    card = _card(eng, owner, "convert_estimate", {"estimate": quote, "no_tax": True})
    assert _warnings(card) == [NO_TAX]
    assert ["Total", "100.00 USD"] in _rows(card)
    assert _approve(eng, owner, card)["data"]["total"] == "100.00"
    # an item that holds "no tax" needs no question
    _hold(eng, owner, ["Copper Wire"], [])
    other = _quote(eng, owner, Copper_Wire=2)
    out = _within(eng, owner, "convert_estimate", {"estimate": other})
    assert out["data"]["total"] == "56.00"


def test_a_tax_named_for_the_invoice_of_a_quote_is_on_every_line(books):
    eng, owner = books
    _taxes(eng, owner, "VAT")
    quote = _quote(eng, owner, Copper_Wire=2)
    card = _card(eng, owner, "convert_estimate", {"estimate": quote, "taxes": ["VAT"]})
    assert ["Tax", "VAT on 56.00 = 5.60"] in _rows(card)
    assert _warnings(card) == []
    assert _approve(eng, owner, card)["data"]["total"] == "61.60"


def test_a_draft_of_a_quote_keeps_the_tax(books):
    eng, owner = books
    _vat_on_beams(eng, owner)
    quote = _quote(eng, owner, Steel_Beam=2)
    posted = _approve(eng, owner, _card(eng, owner, "convert_estimate", {"estimate": quote, "submit": False}))
    assert posted["data"]["total"] == "110.00"
    assert _invoice(eng, posted["data"]["number"])["status"] == "draft"
    assert _tax_of(eng, posted["data"]["number"]) == D("10.00")


def test_a_deposit_comes_off_the_invoice_of_a_quote_that_carries_tax(books):
    eng, owner = books
    _vat_on_beams(eng, owner)
    _post(eng, owner, "add_account", {"name": "Customer Deposits", "parent": "2000", "number": "2160"})
    quote = _quote(eng, owner, Steel_Beam=4)  # 200.00
    deposit = _post(eng, owner, "request_deposit", {"estimate": quote, "percent": "20", "account": "2160",
                                                    "taxes": ["VAT"]})
    assert deposit["data"]["total"] == "44.00"  # 40.00 and 4.00 of tax
    card = _card(eng, owner, "convert_estimate", {"estimate": quote})
    rows = _rows(card)
    assert ["Less deposit", f"{deposit['data']['number']}: -40.00 plus VAT -4.00"] in rows
    assert ["Tax", "VAT on 160.00 = 16.00"] in rows  # the goods' 20.00 less the deposit's 4.00
    assert ["Total", "176.00 USD"] in rows
    posted = _approve(eng, owner, card)
    assert posted["data"]["total"] == "176.00"
    assert _tax_of(eng, posted["data"]["number"]) == D("16.00")


def test_books_with_no_tax_give_the_tax_row_of_a_new_invoice_on_the_invoice_of_a_quote(books):
    eng, owner = books
    quote = _quote(eng, owner, Steel_Beam=2)
    card = _card(eng, owner, "convert_estimate", {"estimate": quote})
    # the one row that says no line has a tax, as the card of a new invoice has it; no tax figure, no note
    assert [r for r in _rows(card) if r[0] in ("Tax", "Untaxed", "Tax note", "No tax")] == [
        ["Tax", "No tax on any line."]]
    assert _warnings(card) == []
    assert [b["text"] for b in card["books"]][:2] == ["Accounts Receivable (Acme Corporation) +100.00",
                                                      "Sales +100.00"]
    assert _approve(eng, owner, card)["data"]["total"] == "100.00"

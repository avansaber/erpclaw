"""An invoice for an order taken outside the books: its outside order id is kept and refused on repeat.

Another plugin bills a counter or web order through `make_invoice` with the order's own id. The id is stored
on the invoice, once per company: a second invoice with the same id is refused, in its preview and again under
the chain lock of the write. The given prices hold to the cent, and shipping is an account line.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import func, select

from erpclaw_core import models as m
from erpclaw_core.common import Refusal
from erpclaw_sales import tables as t

from make_books import Books, books, play  # books: the fixture

D = Decimal


@pytest.fixture
def shop(books: Books, monkeypatch):
    """Hooli; Fitting, a service at 100.00; income account 4200 Consulting; VAT 10% on sales."""
    books.customer("Hooli", "payables@hooli.example")
    books.item("Fitting", "100.00")
    books.income_account("4200", "Consulting")
    play(books.engine, books.owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "10"},
         "2026-01-01", monkeypatch)
    books.plant(monkeypatch)
    return books


def _order(books: Books, outside: str | None, *lines: dict) -> dict:
    out = {"customer_id": books.ids["Hooli"],
           "lines": list(lines) or [{"item_id": books.ids["Fitting"], "quantity": "1"}]}
    if outside is not None:
        out["outside_order_id"] = outside
    return out


def _counts(books: Books) -> tuple[int, int]:
    with books.engine.connect() as conn:
        invoices = conn.execute(select(func.count()).select_from(t.invoice).where(
            t.invoice.c.company_id == books.company)).scalar_one()
        postings = conn.execute(select(func.count()).select_from(m.posting).where(
            m.posting.c.company_id == books.company, m.posting.c.voucher_type == "sales_invoice")).scalar_one()
    return invoices, postings


def test_outside_id_refused_on_repeat(shop: Books):
    """Test 5: the first invoice for outside order shop-1042 commits as INV-2026-00001 with the id stored; a
    second for the same id is refused `outside_order_used` at its preview and posts nothing; two in one card
    pass their previews but the write refuses the second under the chain lock, so the card stores nothing; a
    different id commits."""
    _, out = shop.make([_order(shop, " shop-1042 ")])
    assert out.status == "committed", out.text
    assert out.data["numbers"] == ["INV-2026-00001"]
    assert shop.invoice("INV-2026-00001")["outside_order_id"] == "shop-1042"
    with pytest.raises(Refusal) as exc:
        shop.make([_order(shop, "shop-1042")])
    assert exc.value.code == "outside_order_used"
    assert exc.value.message == "Outside order shop-1042 is already invoiced as INV-2026-00001."
    assert _counts(shop) == (1, 1)
    _, out = shop.make([_order(shop, "shop-1050"), _order(shop, "shop-1050")])
    assert out.status == "refused", out.text
    assert out.data["code"] == "outside_order_used"
    assert _counts(shop) == (1, 1)
    _, out = shop.make([_order(shop, "shop-1043")])
    assert out.status == "committed", out.text
    assert out.data["numbers"] == ["INV-2026-00002"]
    assert shop.invoice("INV-2026-00002")["outside_order_id"] == "shop-1043"
    for bad in ("", "   ", "x" * 61):
        with pytest.raises(Refusal) as exc:
            shop.make([_order(shop, bad)])
        assert exc.value.code == "service_input", bad
    assert _counts(shop) == (2, 2)


def test_outside_invoice_keeps_given_amounts(shop: Books):
    """Test 6: outside order shop-1043 billed at its own prices: 1 Fitting at 29.99 with VAT, and 4.00
    shipping on 4200: item 29.99, tax 3.00, shipping 4.00, total 36.99, each to the cent."""
    _, out = shop.make([_order(
        shop, "shop-1043",
        {"item_id": shop.ids["Fitting"], "quantity": "1", "rate": "29.99", "taxes": ["VAT"]},
        {"account_id": shop.ids["4200 Consulting"], "amount": "4.00", "note": "Shipping"})])
    assert out.status == "committed", out.text
    made = out.data["outs"][0]
    assert made["total"] == "36.99"
    assert ("Tax", "VAT on 29.99 = 3.00") in [(r["label"], r["value"]) for r in made["card_rows"]]
    inv = shop.invoice("INV-2026-00001")
    assert inv["total"] == D("36.99") and inv["outside_order_id"] == "shop-1043"
    assert shop.posting("sales_invoice", inv["id"]) == [
        ("1200", "Hooli", D("36.99"), D("0.00")), ("2210", None, D("0.00"), D("3.00")),
        ("4100", None, D("0.00"), D("29.99")), ("4200", None, D("0.00"), D("4.00"))]
    with shop.engine.connect() as conn:
        lines = conn.execute(select(t.invoice_line.c.rate, t.invoice_line.c.amount, t.invoice_line.c.note).where(
            t.invoice_line.c.invoice_id == inv["id"]).order_by(t.invoice_line.c.line_no)).all()
    assert [tuple(r) for r in lines] == [(D("29.99"), D("29.99"), None), (D("4.00"), D("4.00"), "Shipping")]


def test_given_rate_kept_without_outside_id(shop: Books):
    """Test 7: with no outside id, 1 Pipe Fitting at a given 100.00 while its item rate is 90.00 commits at
    100.00 and stores no outside id."""
    shop.item("Pipe Fitting", "90.00")
    _, out = shop.make([_order(shop, None, {"item_id": shop.ids["Pipe Fitting"], "quantity": "1",
                                            "rate": "100.00"})])
    assert out.status == "committed", out.text
    inv = shop.invoice("INV-2026-00001")
    assert inv["total"] == D("100.00")
    assert inv.get("outside_order_id") is None

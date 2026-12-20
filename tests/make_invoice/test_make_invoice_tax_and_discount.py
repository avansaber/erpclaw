"""Tax and a creation discount on an invoice made for another plugin.

The made invoice goes through the same invoice, tax and discount math as the owner's `create_invoice`: the
same lines give the same total, the same posting and the same stored tax rows. A stock line is issued once,
by the made invoice itself.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.db import metadata
from erpclaw_core.plugins import call_service
from erpclaw_sales import tables as t
from erpclaw_stock import service as stock

import maker_plugin
from make_books import Books, books, play  # books: the fixture

D = Decimal


@pytest.fixture
def taxed(books: Books, monkeypatch):
    """Hooli; Fitting, a service at 100.00; Copper Wire, 60 in stock at 18.00 each (1,080.00); VAT 10% on
    sales from the books' start."""
    books.customer("Hooli", "payables@hooli.example")
    books.item("Fitting", "100.00")
    books.warehouse("Main Warehouse", default=True)
    books.stock_item("Copper Wire", "28.00", "Main Warehouse")
    books.receive("Copper Wire", "Main Warehouse", "60", "18.00", date(2026, 10, 1))
    play(books.engine, books.owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "10"},
         "2026-01-01", monkeypatch)
    books.plant(monkeypatch)
    return books


def _invoice(books: Books, *lines: dict, **extra) -> dict:
    return {"customer_id": books.ids["Hooli"], "lines": list(lines), **extra}


def _fitting(books: Books, **extra) -> dict:
    return {"item_id": books.ids["Fitting"], "quantity": "1", **extra}


def _preview(books: Books, invoice: dict) -> dict:
    with books.engine.connect() as conn:
        return call_service(company_ctx(conn, company_id=books.company), maker_plugin.NAME,
                            "sales.preview_make_invoice", invoice)


def _rows(out: dict) -> list[tuple[str, str]]:
    return [(row["label"], row["value"]) for row in out["card_rows"]]


def _legs(out: dict) -> list[tuple]:
    return sorted((ln["account_number"], ln["party"], ln["debit"], ln["credit"]) for ln in out["lines"])


def _tax_rows(books: Books, invoice_id: str, kind: str = "tax") -> list[tuple]:
    """An invoice's stored tax rows of one kind, by line: line, tax, base, amount."""
    tax_line = metadata.tables["tax_line"]
    with books.engine.connect() as conn:
        return [tuple(r) for r in conn.execute(select(
            tax_line.c.line_no, tax_line.c.tax_rate_id, tax_line.c.base, tax_line.c.amount).where(
            tax_line.c.company_id == books.company, tax_line.c.voucher_type == "sales_invoice",
            tax_line.c.voucher_id == invoice_id, tax_line.c.kind == kind).order_by(tax_line.c.line_no))]


def _vat(books: Books) -> str:
    tax_rate = metadata.tables["tax_rate"]
    with books.engine.connect() as conn:
        return conn.execute(select(tax_rate.c.id).where(
            tax_rate.c.company_id == books.company, tax_rate.c.name == "VAT")).scalar_one()


def test_taxed_line_through_service_equals_tool(taxed: Books):
    """Test 1: two Fitting lines with VAT owe 220.00. The preview and the write show the output-tax leg, a Tax
    card row and the tax rows they read; the same lines through `create_invoice` give the same total, the same
    posting and the same stored tax rows."""
    vat = _vat(taxed)
    invoice = _invoice(taxed, _fitting(taxed, taxes=["VAT"]), _fitting(taxed, taxes=[" VAT ", ""]))
    preview = _preview(taxed, invoice)
    assert preview["total"] == "220.00"
    assert _legs(preview) == [("1200", "Hooli", "220.00", "0.00"), ("2210", "", "0.00", "20.00"),
                              ("4100", "", "0.00", "200.00")]
    assert ("Tax", "VAT on 200.00 = 20.00") in _rows(preview)
    assert _rows(preview)[-1] == ("Total", "220.00 USD")
    assert ["tax_rate", vat] in preview["read_set"]
    _, out = taxed.make([invoice])
    assert out.status == "committed", out.text
    assert out.data["numbers"] == ["INV-2026-00001"]
    made = out.data["outs"][0]
    assert made["total"] == "220.00" and _legs(made) == _legs(preview)
    assert made["card_rows"] == preview["card_rows"]
    service = taxed.invoice("INV-2026-00001")
    assert service["total"] == D("220.00") and service["outstanding"] == D("220.00")
    assert service["made_by"] == maker_plugin.NAME
    assert taxed.posting("sales_invoice", service["id"]) == [
        ("1200", "Hooli", D("220.00"), D("0.00")), ("2210", None, D("0.00"), D("20.00")),
        ("4100", None, D("0.00"), D("200.00"))]
    stored = _tax_rows(taxed, service["id"])
    assert stored == [(1, vat, D("100.00"), D("10.00")), (2, vat, D("100.00"), D("10.00"))]
    tax_line = metadata.tables["tax_line"]
    with taxed.engine.connect() as conn:
        line_ids = conn.execute(select(tax_line.c.id).where(
            tax_line.c.voucher_id == service["id"])).scalars().all()
    assert {("tax_line", i) for i in line_ids} <= {tuple(r) for r in made["read_set"]}
    play(taxed.engine, taxed.owner, "create_invoice", {
        "customer": "Hooli", "items": [{"item": "Fitting", "quantity": "1", "taxes": ["VAT"]},
                                       {"item": "Fitting", "quantity": "1", "taxes": ["VAT"]}]},
         None, taxed.monkeypatch)
    tool = taxed.invoice("INV-2026-00002")
    assert tool["total"] == service["total"] and tool["made_by"] is None
    assert taxed.posting("sales_invoice", tool["id"]) == taxed.posting("sales_invoice", service["id"])
    for kind in ("tax", "base"):
        assert _tax_rows(taxed, tool["id"], kind) == _tax_rows(taxed, service["id"], kind)


def test_creation_discount_percent_and_amount(taxed: Books):
    """Test 2: 1 Fitting at 100.00 less 10 percent owes 90.00, less 5.00 owes 95.00, each stored as the tool
    stores it, with a Discount card row; both at once are refused `discount_both`, and an opening invoice
    takes no discount, no tax and no outside order id."""
    percent = _preview(taxed, _invoice(taxed, _fitting(taxed), discount_percent="10"))
    assert percent["total"] == "90.00"
    assert ("Discount", "10.00 USD (10%)") in _rows(percent)
    assert _legs(percent) == [("1200", "Hooli", "90.00", "0.00"), ("4100", "", "0.00", "90.00")]
    _, out = taxed.make([_invoice(taxed, _fitting(taxed), discount_percent="10"),
                         _invoice(taxed, _fitting(taxed), discount_amount="5.00")])
    assert out.status == "committed", out.text
    assert [o["total"] for o in out.data["outs"]] == ["90.00", "95.00"]
    assert ("Discount", "5.00 USD") in _rows(out.data["outs"][1])
    first, second = taxed.invoice("INV-2026-00001"), taxed.invoice("INV-2026-00002")
    assert (first["total"], first["discount_percent"], first["discount_amount"]) == (D("90.00"), D("10"),
                                                                                      D("10.00"))
    assert (second["total"], second["discount_percent"], second["discount_amount"]) == (D("95.00"), None,
                                                                                        D("5.00"))
    assert taxed.posting("sales_invoice", second["id"]) == [
        ("1200", "Hooli", D("95.00"), D("0.00")), ("4100", None, D("0.00"), D("95.00"))]
    play(taxed.engine, taxed.owner, "create_invoice", {
        "customer": "Hooli", "items": [{"item": "Fitting", "quantity": "1"}], "discount_amount": "5.00"},
         None, taxed.monkeypatch)
    tool = taxed.invoice("INV-2026-00003")
    assert (tool["total"], tool["discount_amount"]) == (second["total"], second["discount_amount"])
    assert taxed.posting("sales_invoice", tool["id"]) == taxed.posting("sales_invoice", second["id"])
    with pytest.raises(Refusal) as exc:
        taxed.make([_invoice(taxed, _fitting(taxed), discount_percent="10", discount_amount="5.00")])
    assert exc.value.code == "discount_both"
    with pytest.raises(Refusal) as exc:
        taxed.make([_invoice(taxed, _fitting(taxed), discount_amount="100.00")])
    assert exc.value.code == "discount_exceeds_total"
    with pytest.raises(Refusal) as exc:
        taxed.make([_invoice(taxed, _fitting(taxed, taxes=["GST"]))])
    assert exc.value.code == "tax_unknown"
    taxed.opening_account()
    opening = {"customer_id": taxed.ids["Hooli"], "lines": [{"amount": "10.00"}],
               "opening": {"original_date": "2025-12-18", "old_number": "QB-1"}}
    for extra in ({"discount_amount": "1.00"}, {"outside_order_id": "shop-1"},
                  {"lines": [{"amount": "10.00", "taxes": ["VAT"]}]}):
        with pytest.raises(Refusal) as exc:
            taxed.make([{**opening, **extra}])
        assert exc.value.code == "opening_fields", extra
    with taxed.engine.connect() as conn:
        assert conn.execute(select(func.count()).select_from(t.invoice).where(
            t.invoice.c.company_id == taxed.company)).scalar_one() == 3


def test_discount_comes_off_before_tax(taxed: Books):
    """Test 3: 1 Fitting at 100.00 less 10 percent with VAT: the tax is on the discounted 90.00, so 9.00, and
    the customer owes 99.00; `create_invoice` with the same line gives the same figures."""
    invoice = _invoice(taxed, _fitting(taxed, taxes=["VAT"]), discount_percent="10")
    preview = _preview(taxed, invoice)
    assert preview["total"] == "99.00"
    assert ("Discount", "10.00 USD (10%)") in _rows(preview) and ("Tax", "VAT on 90.00 = 9.00") in _rows(preview)
    _, out = taxed.make([invoice])
    assert out.status == "committed", out.text
    service = taxed.invoice("INV-2026-00001")
    assert service["total"] == D("99.00") and service["discount_amount"] == D("10.00")
    assert taxed.posting("sales_invoice", service["id"]) == [
        ("1200", "Hooli", D("99.00"), D("0.00")), ("2210", None, D("0.00"), D("9.00")),
        ("4100", None, D("0.00"), D("90.00"))]
    play(taxed.engine, taxed.owner, "create_invoice", {
        "customer": "Hooli", "items": [{"item": "Fitting", "quantity": "1", "taxes": ["VAT"]}],
        "discount_percent": "10"}, None, taxed.monkeypatch)
    tool = taxed.invoice("INV-2026-00002")
    assert tool["total"] == service["total"]
    assert taxed.posting("sales_invoice", tool["id"]) == taxed.posting("sales_invoice", service["id"])
    assert _tax_rows(taxed, tool["id"]) == _tax_rows(taxed, service["id"])


def test_taxed_stock_line_issues_once(taxed: Books):
    """Test 4: 4 Copper Wire at 28.00 with VAT owe 123.20; the made invoice issues the 4 itself, once: on hand
    goes from 60 to 56 and one cost-of-goods-sold line of 72.00 posts."""
    invoice = _invoice(taxed, {"item_id": taxed.ids["Copper Wire"], "quantity": "4", "taxes": ["VAT"]})
    preview = _preview(taxed, invoice)
    assert preview["total"] == "123.20"
    _, out = taxed.make([invoice])
    assert out.status == "committed", out.text
    inv = taxed.invoice("INV-2026-00001")
    assert inv["total"] == D("123.20")
    assert taxed.posting("sales_invoice", inv["id"]) == [
        ("1200", "Hooli", D("123.20"), D("0.00")), ("1300", None, D("0.00"), D("72.00")),
        ("2210", None, D("0.00"), D("11.20")), ("4100", None, D("0.00"), D("112.00")),
        ("5100", None, D("72.00"), D("0.00"))]
    assert _legs(preview) == _legs(out.data["outs"][0])
    with taxed.engine.connect() as conn:
        issues = conn.execute(select(t.invoice_issue).where(
            t.invoice_issue.c.company_id == taxed.company)).mappings().all()
        cogs = conn.execute(select(m.ledger_entry.c.debit).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.ledger_entry.c.company_id == taxed.company, m.account.c.number == "5100")).scalars().all()
    assert len(issues) == 1 and issues[0]["quantity"] == D("4") and issues[0]["cost"] == D("72.00")
    assert cogs == [D("72.00")]
    with taxed.engine.connect() as conn:
        held = stock.on_hand(company_ctx(conn, company_id=taxed.company), taxed.ids["Copper Wire"],
                             taxed.ids["Main Warehouse"])
    assert held == (D("56"), D("1008.00"))

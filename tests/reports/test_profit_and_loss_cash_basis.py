"""Profit and loss on a cash basis.

The income and expense lines of an invoice or a bill count by the share paid in books money, on each payment's
date, and come off again on the date a payment is reversed. Credit notes, discounts, write-offs and supplier
credits count nothing; cost of goods sold and every other posting count on their own date. Each document is made
through the door with today set to its date, so the books hold real invoices, bills and payments.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

import service_plugins as sp
from conftest import drop_everything, empty_books
from erpclaw_core import db, door, ledger, setup
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_core.plugins import Plugin, disable_plugin, enabled_plugins, load_plugins
from erpclaw_reports import GetReport, run_report

TODAY = "2026-11-15"
CUSTOMER = "Acme Corporation"
SUPPLIER = "City Landlord"
OCT = ("2026-10-01", "2026-10-31")
NOV = ("2026-11-01", "2026-11-15")
CASH = "1100"
CASH_HEAD = "Profit for October 2026 on a cash basis is"


def _approve(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _approve(eng, owner, "set_up_company", {
            "name": "Cash Basis Co", "currency": "USD", "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"})
        _approve(eng, owner, "add_customer", {"name": CUSTOMER})
        _approve(eng, owner, "add_supplier", {"name": SUPPLIER})
        _approve(eng, owner, "add_item", {"name": "Service", "price": "100.00"})
        yield eng, owner, monkeypatch
    finally:
        drop_everything(eng)
        eng.dispose()


def _on(books, day, action, fields):
    """One card played with today set to the day, so the document is dated on it."""
    eng, owner, monkeypatch = books
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    try:
        return _approve(eng, owner, action, fields)
    finally:
        monkeypatch.setenv("ERPCLAW_TODAY", TODAY)


def _invoice(books, day, quantity="10", **more):
    return _on(books, day, "create_invoice", {
        "customer": CUSTOMER, "items": [{"item": "Service", "quantity": quantity, **more}]})["data"]["number"]


def _pay(books, day, amount, invoice):
    return _on(books, day, "record_payment", {
        "customer": CUSTOMER, "amount": amount, "date": day, "invoice": invoice})["data"]["number"]


def _bill(books, day, amount, account="Rent"):
    return _on(books, day, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": account, "amount": amount}], "date": day})["data"]["number"]


def _pay_supplier(books, day, amount):
    return _on(books, day, "pay_supplier", {
        "supplier": SUPPLIER, "amount": amount, "date": day})["data"]["number"]


def _report(books, window, basis=None):
    eng, owner, _ = books
    fields = {"report": "profit_and_loss", "period": {"kind": "from_to", "start": window[0], "end": window[1]}}
    if basis is not None:
        fields["basis"] = basis
    return door.act(eng, "get_report", fields, owner)


def _pl(books, window, basis=None):
    res = _report(books, window, basis)
    assert res["kind"] == "read", res
    return res


def _leaves(res) -> dict[str, str]:
    """The leaf rows, number to amount (a group row is a number ending in 000)."""
    return {r["number"]: r["amount"] for r in res["data"]["rows"] if not r["number"].endswith("000")}


def _figures(res) -> tuple[Decimal, Decimal, Decimal]:
    """Income, expense and profit as numbers: a total with no line is written as the accrual basis writes it."""
    return tuple(Decimal(res["data"][key]) for key in ("income_total", "expense_total", "profit"))


def test_part_paid_invoice_counts_each_payment_in_its_period(books):
    number = _invoice(books, "2026-10-05")
    _pay(books, "2026-10-20", "400.00", number)
    _pay(books, "2026-11-10", "600.00", number)
    october = _pl(books, OCT, "cash")
    assert _leaves(october) == {"4100": "400.00"}
    assert _figures(october) == (Decimal("400.00"), 0, Decimal("400.00"))
    assert october["data"]["basis"] == "cash"
    assert october["text"].startswith(f"{CASH_HEAD} 400.00: income 400.00, expense 0.00."), october["text"]
    assert _leaves(_pl(books, NOV, "cash")) == {"4100": "600.00"}
    accrual = _pl(books, OCT)
    assert _leaves(accrual) == {"4100": "1000.00"}
    assert accrual["data"]["basis"] == "accrual"
    november = _pl(books, NOV)
    assert november["data"]["rows"] == [] and november["data"]["basis"] == "accrual"


def test_taxed_invoice_share_rounds_per_line_and_adds_up(books):
    eng, owner, _ = books
    _approve(eng, owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "10"})
    number = _on(books, "2026-10-05", "create_invoice", {
        "customer": CUSTOMER, "items": [{"item": "Service", "quantity": "1", "taxes": ["VAT"]}]})["data"]["number"]
    _pay(books, "2026-10-20", "50.00", number)
    _pay(books, "2026-11-10", "60.00", number)
    october, november = _leaves(_pl(books, OCT, "cash")), _leaves(_pl(books, NOV, "cash"))
    assert october == {"4100": "45.45"}
    assert november == {"4100": "54.55"}
    whole = _leaves(_pl(books, ("2026-10-01", TODAY), "cash"))
    assert whole == {"4100": "100.00"} == _leaves(_pl(books, ("2026-10-01", TODAY)))


def test_discount_counts_no_income(books):
    number = _invoice(books, "2026-10-05", quantity="2")
    _on(books, "2026-10-06", "apply_invoice_discount", {"invoice": number, "amount": "20.00"})
    _pay(books, "2026-10-20", "180.00", number)
    assert _leaves(_pl(books, OCT, "cash")) == {"4100": "180.00"}
    accrual = _pl(books, OCT)
    assert _leaves(accrual) == {"4100": "200.00", "4120": "-20.00"}
    assert accrual["data"]["income_total"] == "180.00"


def test_write_off_counts_neither_income_nor_bad_debt(books):
    number = _invoice(books, "2026-10-05", quantity="3")
    _pay(books, "2026-10-10", "100.00", number)
    _on(books, "2026-10-25", "write_off_invoice", {"invoice": number})
    cash = _pl(books, OCT, "cash")
    assert _leaves(cash) == {"4100": "100.00"}
    assert cash["data"]["profit"] == "100.00"
    assert _leaves(_pl(books, OCT)) == {"4100": "300.00", "6830": "200.00"}


def test_credit_note_counts_no_income(books):
    number = _invoice(books, "2026-10-05", quantity="5")
    _on(books, "2026-10-08", "create_credit_note", {
        "invoice": number, "items": [{"item": "Service", "quantity": "1"}]})
    _pay(books, "2026-11-05", "400.00", number)
    october = _pl(books, OCT, "cash")
    assert october["data"]["rows"] == [] and _figures(october) == (0, 0, 0)
    assert october["data"]["basis"] == "cash"
    assert _leaves(_pl(books, NOV, "cash")) == {"4100": "400.00"}
    assert _leaves(_pl(books, OCT)) == {"4100": "500.00", "4130": "-100.00"}


def test_part_paid_bill_counts_each_payment_in_its_period(books):
    _bill(books, "2026-10-01", "300.00")
    _pay_supplier(books, "2026-10-15", "120.00")
    _pay_supplier(books, "2026-11-05", "180.00")
    october = _pl(books, OCT, "cash")
    assert _leaves(october) == {"6100": "120.00"}
    assert october["data"]["profit"] == "-120.00"
    assert _leaves(_pl(books, NOV, "cash")) == {"6100": "180.00"}
    assert _leaves(_pl(books, OCT)) == {"6100": "300.00"}


def _paid_and_reversed(books):
    number = _invoice(books, "2026-10-05")
    payment = _pay(books, "2026-10-20", "1000.00", number)
    _on(books, "2026-11-03", "reverse_payment", {"payment": payment, "date": "2026-11-03"})
    bill = _bill(books, "2026-10-01", "300.00")
    paid = _pay_supplier(books, "2026-10-15", "300.00")
    _on(books, "2026-11-03", "reverse_supplier_payment", {"payment": paid, "date": "2026-11-03"})
    return number, bill


def _reversed_figures(books):
    assert _leaves(_pl(books, OCT, "cash")) == {"4100": "1000.00", "6100": "300.00"}
    assert _leaves(_pl(books, NOV, "cash")) == {"4100": "-1000.00", "6100": "-300.00"}
    assert _pl(books, ("2026-10-01", TODAY), "cash")["data"]["rows"] == []


def test_reversed_payment_counts_back_on_its_own_date(books):
    _paid_and_reversed(books)
    _reversed_figures(books)


def test_cancelled_invoice_and_bill_count_nothing_more(books):
    number, bill = _paid_and_reversed(books)
    _on(books, "2026-11-04", "cancel_invoice", {"invoice": number, "date": "2026-11-04"})
    _on(books, "2026-11-04", "cancel_bill", {"bill": bill, "date": "2026-11-04"})
    _reversed_figures(books)


def _harvest() -> Plugin:
    return Plugin(
        manifest=sp.manifest("harvest", voucher_types=["harvest_sale"]),
        kind="business-module", title="Harvest", adds="Fruit sales.", artifact_digest="0" * 64)


def test_an_unknown_posting_type_is_refused_by_name(books):
    eng, owner, monkeypatch = books
    load_plugins()
    sp.install(monkeypatch, eng, _harvest())
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        cash, sales = ledger.account_by_number(ctx, CASH), ledger.account_by_number(ctx, "4100")
        ledger.post(ctx, date(2026, 10, 10), "harvest_sale", new_id(), [
            ledger.Line(cash["id"], debit=Decimal("50.00")), ledger.Line(sales["id"], credit=Decimal("50.00"))])
    refused = _report(books, OCT, "cash")
    assert refused["kind"] == "refusal" and refused["code"] == "cash_basis_unknown_posting", refused
    assert "harvest_sale" in refused["text"]
    assert _leaves(_pl(books, OCT)) == {"4100": "50.00"}


def test_cash_basis_with_sales_off_is_refused_by_name(books):
    eng, owner, _ = books
    number = _invoice(books, "2026-10-05")
    _pay(books, "2026-10-20", "400.00", number)
    with eng.begin() as conn:
        on = enabled_plugins(conn)
        for name in ("year_end", "sales_documents", "payments", "warehouse"):
            if name in on:
                disable_plugin(conn, name)
        disable_plugin(conn, "sales")
    with eng.connect() as conn:
        with pytest.raises(Refusal) as caught:
            run_report(company_ctx(conn), GetReport(
                report="profit_and_loss", basis="cash",
                period={"kind": "from_to", "start": OCT[0], "end": OCT[1]}))
    assert caught.value.code == "plugin_not_enabled"
    assert caught.value.data == {"plugin": "sales"}
    assert caught.value.message == ("Profit and loss on a cash basis needs the sales app, which is off in these "
                                    "books. Nothing was changed.")
    assert _report(books, OCT, "cash")["kind"] == "switch_on"
    assert _leaves(_pl(books, OCT)) == {"4100": "1000.00"}


def test_accrual_is_unchanged_with_and_without_the_field(books):
    number = _invoice(books, "2026-10-05")
    _pay(books, "2026-10-20", "400.00", number)
    plain, accrual = _pl(books, OCT), _pl(books, OCT, "accrual")
    assert plain["text"] == accrual["text"] == (
        "Profit for October 2026 is 1,000.00: income 1,000.00, expense 0.00.\n  4100 Sales  1,000.00")
    assert plain["data"] == accrual["data"]
    assert plain["data"]["basis"] == "accrual"
    assert _leaves(plain) == {"4100": "1000.00"}


FREIGHT_SUPPLIER = "Elm Bearing Foundry"


def _stocked_with_freight(books, bill_day, receipt_day):
    """Main Warehouse and a Widget kept in stock, Freight In, a freight bill of 50.00 from the landlord's books
    supplier, and 10 Widgets received from another supplier, still owed."""
    from erpclaw_core import masters
    from erpclaw_stock import service as stock

    eng, owner, _ = books
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        stock.create_warehouse(ctx, "Main Warehouse", default=True)
        item = masters.create_item(ctx, "Widget", Decimal("12.00"), "each")
        stock.make_stock_item(ctx, item, "fifo", None)
        masters.create_party(ctx, "supplier", FREIGHT_SUPPLIER)
    _approve(eng, owner, "add_account", {"name": "Freight In", "parent": "6000", "number": "6010"})
    bill = _bill(books, bill_day, "50.00", account="6010")
    receipt = _on(books, receipt_day, "record_goods_received", {
        "supplier": FREIGHT_SUPPLIER, "lines": [{"item": "Widget", "quantity": "10", "rate": "12.00"}],
        "settlement": "still_owed", "warehouse": "Main Warehouse", "date": receipt_day})["data"]["number"]
    return bill, receipt


def test_landed_cost_follows_its_bills_payment(books):
    bill, receipt = _stocked_with_freight(books, "2026-10-01", "2026-10-01")
    _on(books, "2026-10-10", "add_landed_cost", {
        "receipts": [receipt], "charge": "50.00", "bill": bill, "date": "2026-10-10"})
    october = _pl(books, OCT, "cash")
    assert _leaves(october) == {} and _figures(october) == (0, 0, 0)
    _pay_supplier(books, "2026-11-05", "50.00")
    assert _leaves(_pl(books, OCT, "cash")) == {}
    assert _leaves(_pl(books, NOV, "cash")) == {}
    assert _leaves(_pl(books, OCT)) == {}


def test_a_landed_cost_on_a_bill_paid_before_it_counts_back(books):
    bill, receipt = _stocked_with_freight(books, "2026-09-20", "2026-09-20")
    _pay_supplier(books, "2026-09-25", "50.00")
    _on(books, "2026-10-10", "add_landed_cost", {
        "receipts": [receipt], "charge": "50.00", "bill": bill, "date": "2026-10-10"})
    september = ("2026-09-01", "2026-09-30")
    assert _leaves(_pl(books, september, "cash")) == {"6010": "50.00"} == _leaves(_pl(books, september))
    assert _leaves(_pl(books, OCT, "cash")) == {"6010": "-50.00"} == _leaves(_pl(books, OCT))


@pytest.fixture
def no_outside_rates(monkeypatch, tmp_path):
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))


def test_foreign_invoice_counts_its_books_share_and_the_realised_gain(books, no_outside_rates):
    number = _on(books, "2026-10-05", "create_invoice", {
        "customer": CUSTOMER, "items": [{"item": "Service", "quantity": "1", "rate": "100.00"}],
        "currency": "EUR", "rate": "1.10"})["data"]["number"]
    _on(books, "2026-10-20", "record_payment", {
        "invoice": number, "amount": "50.00", "rate": "1.20", "date": "2026-10-20"})
    _on(books, "2026-11-05", "record_payment", {
        "invoice": number, "amount": "50.00", "rate": "1.10", "date": "2026-11-05"})
    october = _pl(books, OCT, "cash")
    assert _leaves(october) == {"4100": "55.00", "6810": "-5.00"}
    assert october["data"]["profit"] == "60.00"
    assert _leaves(_pl(books, NOV, "cash")) == {"4100": "55.00"}


def test_a_foreign_bill_counts_its_books_share(books, no_outside_rates):
    eng, owner, _ = books
    _approve(eng, owner, "set_exchange_rate", {"currency": "EUR", "rate": "1.10", "date": "2026-10-05"})
    _on(books, "2026-10-05", "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Rent", "amount": "100.00"}], "date": "2026-10-05",
        "currency": "EUR"})
    _on(books, "2026-10-20", "pay_supplier", {
        "supplier": SUPPLIER, "amount": "50.00", "currency": "EUR", "rate": "1.20", "date": "2026-10-20"})
    _on(books, "2026-11-05", "pay_supplier", {
        "supplier": SUPPLIER, "amount": "50.00", "currency": "EUR", "rate": "1.10", "date": "2026-11-05"})
    october, november = _leaves(_pl(books, OCT, "cash")), _leaves(_pl(books, NOV, "cash"))
    assert october["6100"] == "55.00" and november["6100"] == "55.00"
    assert _leaves(_pl(books, OCT))["6100"] == "110.00"

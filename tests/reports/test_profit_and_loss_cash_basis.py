"""Profit and loss on a cash basis.

The income and expense lines of an invoice or a bill count by the share paid in books money, on each payment's
date, and come off again on the date a payment is reversed. Credit notes, discounts, write-offs and supplier
credits count nothing; cost of goods sold and every other posting count on their own date. Each document is made
through the door with today set to its date, so the books hold real invoices, bills and payments.
"""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

import service_plugins as sp
from conftest import drop_everything, empty_books
from erpclaw_core import db, door, ledger, setup
from erpclaw_core import models as m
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


def test_a_landed_cost_undone_after_its_goods_were_sold_adds_up_to_the_books_without_it(books):
    # Bill paid in October, freight 50.00 on 10 Widget at 12.00, 4 sold in October, the freight undone in
    # November: it takes 20.00 back out of cost of goods on the day of the undo. October and November together
    # give cost of goods 48.00 and Freight In 50.00, as without the freight; cash and accrual agree.
    bill, receipt = _stocked_with_freight(books, "2026-10-01", "2026-10-01")
    _pay_supplier(books, "2026-10-02", "50.00")
    _on(books, "2026-10-05", "add_landed_cost", {
        "receipts": [receipt], "charge": "50.00", "bill": bill, "date": "2026-10-05"})
    sale = _on(books, "2026-10-10", "create_invoice", {
        "customer": CUSTOMER, "items": [{"item": "Widget", "quantity": "4", "rate": "20.00"}]})["data"]["number"]
    _pay(books, "2026-10-10", "80.00", sale)
    _on(books, "2026-11-05", "reverse_landed_cost", {"landed_cost": "LC-2026-00001", "date": "2026-11-05"})

    def costs(window, basis=None):
        return {k: v for k, v in _leaves(_pl(books, window, basis)).items() if k in ("5100", "6010")}

    assert costs(OCT, "cash") == {"5100": "68.00"} == costs(OCT)
    assert costs(NOV, "cash") == {"5100": "-20.00", "6010": "50.00"} == costs(NOV)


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


# ---------------------------------------------------------------- one set of books, document after document
#
# Each step plays its documents through the door and checks what they change in three answers: cash October,
# cash November and accrual October. The books are shared, so a step's figures are what it adds to each answer.

WATCHED = {"cash Oct": (OCT, "cash"), "cash Nov": (NOV, "cash"), "accrual Oct": (OCT, None)}
GADGET, WAREHOUSE = "Gadget", "Main Warehouse"
DEPOSITS = {"name": "Customer Deposits", "parent": "2000", "number": "2160"}
DEPOSIT_WORDS = "A deposit counts as income on the day an invoice takes it."
OPENING_NOTE = ("500.00 came in on old invoices. It is not in this profit. The books do not know if your earlier "
                "books were on the cash basis. Say it once and the report is right.")


def _answers(books) -> dict[str, dict]:
    return {name: _pl(books, window, basis) for name, (window, basis) in WATCHED.items()}


def _moved(before: dict, after: dict) -> dict[str, dict[str, str]]:
    """Per watched answer, each leaf whose amount changed, number to the change."""
    out: dict[str, dict[str, str]] = {}
    for name in WATCHED:
        was, now = _leaves(before[name]), _leaves(after[name])
        out[name] = {number: format(Decimal(now.get(number, "0")) - Decimal(was.get(number, "0")), "f")
                     for number in sorted(set(was) | set(now))
                     if Decimal(now.get(number, "0")) != Decimal(was.get(number, "0"))}
    return out


def _profit_moved(before: dict, after: dict, name: str) -> Decimal:
    return Decimal(after[name]["data"]["profit"]) - Decimal(before[name]["data"]["profit"])


def _read(books, action, fields):
    eng, owner, _ = books
    res = door.act(eng, action, fields, owner)
    assert res["kind"] == "read", res
    return res


def _opening_invoice(books, customer: str, old_number: str, amount: str) -> str:
    """An invoice brought in from earlier books through the move-in import; its new number."""
    from move_in_support import hold_csv

    eng, owner, _ = books
    hold_csv(eng, owner["name"], "open-invoices.csv", (
        "Customer,Invoice No,Invoice Date,Due Date,Open Amount\n"
        f"{customer},{old_number},2024-12-18,2025-01-17,{amount}\n").encode())
    _approve(eng, owner, "import_movein_open_invoices", {
        "file": "open-invoices.csv", "source": "spreadsheet",
        "column_map": {"Customer": "customer", "Invoice No": "old_number", "Invoice Date": "original_date",
                       "Due Date": "due_date", "Open Amount": "open_amount"}})
    listed = _read(books, "list_invoices", {"customer": customer})
    assert listed["data"]["count"] == 1, listed
    (number,) = re.findall(r"INV-\d{4}-\d{5}", listed["text"])
    return number


def _invoice_on_accounts(books, monkeypatch, day: str, lines: dict[str, str]) -> str:
    """An invoice whose lines post to the named income accounts, made by an app through the sales service."""
    from tests.make_invoice import maker_plugin

    eng, owner, _ = books
    sp.install(monkeypatch, eng, maker_plugin.maker(with_check=False))
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        customer = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.kind == "customer",
            m.party.c.name == CUSTOMER)).scalar_one()
        accounts = {number: ledger.account_by_number(ctx, number)["id"] for number in lines}
    made = _on(books, day, maker_plugin.CARD, {"invoices": [{
        "customer_id": customer, "posting_date": day,
        "lines": [{"account_id": accounts[number], "amount": amount} for number, amount in lines.items()]}]})
    (number,) = made["data"]["numbers"]
    return number


def _card_paid_then_charged_back(books, monkeypatch):
    """An invoice of 20.00 paid by card in September, its charge lost in a dispute in October: the chargeback
    20.00 and the dispute fee 12.00 post on the dispute's date."""
    from tests.payments_results.results_support import plant_finding, plant_link, post_results

    eng, owner, _ = books
    card = door.act(eng, "switch_on_plugin", {"plugin": "payments"}, owner)
    if card["kind"] == "card":
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    _approve(eng, owner, "set_up_payments", {})
    _approve(eng, owner, "add_customer", {"name": "Pied Piper"})
    number = _on(books, "2026-09-15", "create_invoice", {
        "customer": "Pied Piper", "items": [{"item": "Service", "quantity": "1", "rate": "20.00"}]})["data"]["number"]
    link = plant_link(eng, "stripe", number, "Pied Piper", "20.00")
    plant_finding(eng, "stripe", "paid", "cs_gadget", "20.00", charge="ch_gadget", link_id=link,
                  invoice=number, occurred="2026-09-16")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-09-16")
    post_results(eng, owner)
    plant_finding(eng, "stripe", "dispute_lost", "dp_gadget", "20.00", charge="ch_gadget", invoice=number,
                  fee="12.00", occurred="2026-10-16")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-10-16")
    post_results(eng, owner)
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)


def test_each_document_counts_on_a_cash_basis_as_its_money_moves(books):
    """Cases 2b, 6, 6b, 7, 9, 12, 16 and 16b of the cash-basis list, as steps on one set of books: two income
    lines each take their share; an opening invoice's payment counts nothing and carries one note line in its
    period only; a delivery and a stock invoice count their cost on their own date; a final netting a deposit
    counts the deposit on its own day and the rest as it is paid; a supplier credit counts no cost; every dated
    posting counts the same on both bases; and at the end the change of money is the profit and every amount left
    out."""
    eng, owner, monkeypatch = books
    _approve(eng, owner, "add_customer", {"name": "Initech"})
    _approve(eng, owner, "add_customer", {"name": "Hooli"})
    _approve(eng, owner, "add_supplier", {"name": "City Power"})
    _approve(eng, owner, "add_warehouse", {"name": WAREHOUSE})
    _approve(eng, owner, "add_item", {
        "name": GADGET, "price": "100.00", "unit": "each", "kind": "stock", "valuation_method": "fifo"})
    _on(books, "2026-09-30", "record_opening_stock", {
        "lines": [{"item": GADGET, "warehouse": WAREHOUSE, "quantity": "10", "rate": "30.00"}],
        "date": "2026-09-30"})
    # one Gadget delivered in September, before the watched months, for the return of the last step to take back
    shipped = _on(books, "2026-09-30", "create_sales_order", {
        "customer": "Hooli", "items": [{"item": GADGET, "quantity": "1"}],
        "delivery_date": "2026-09-30"})["data"]["number"]
    returned = _on(books, "2026-09-30", "deliver_order", {"order": shipped, "date": "2026-09-30"})["data"]["number"]

    # 16: a payment on an invoice from earlier books counts nothing; the cash answer says why
    before = _answers(books)
    assert OPENING_NOTE not in before["cash Oct"]["text"]
    opening = _opening_invoice(books, "Initech", "QB-501", "500.00")
    _on(books, "2026-10-20", "record_payment", {
        "customer": "Initech", "amount": "500.00", "date": "2026-10-20", "invoice": opening})
    after = _answers(books)
    assert _moved(before, after) == {"cash Oct": {}, "cash Nov": {}, "accrual Oct": {}}
    assert after["cash Oct"]["data"]["rows"] == [] and _figures(after["cash Oct"]) == (0, 0, 0)
    assert OPENING_NOTE in after["cash Oct"]["text"].split("\n"), after["cash Oct"]["text"]

    # 2b: two income lines on two accounts each take their share of every payment
    before = after
    two = _invoice_on_accounts(books, monkeypatch, "2026-10-05", {"4100": "300.00", "4130": "200.00"})
    _pay(books, "2026-10-20", "200.00", two)
    _pay(books, "2026-11-10", "300.00", two)
    after = _answers(books)
    assert _moved(before, after) == {"cash Oct": {"4100": "120.00", "4130": "80.00"},
                                     "cash Nov": {"4100": "180.00", "4130": "120.00"},
                                     "accrual Oct": {"4100": "300.00", "4130": "200.00"}}

    # 7: a delivered order counts its cost on the delivery date; its unpaid invoice counts no income
    before = after
    order = _on(books, "2026-10-01", "create_sales_order", {
        "customer": CUSTOMER, "items": [{"item": GADGET, "quantity": "2"}],
        "delivery_date": "2026-10-03"})["data"]["number"]
    _on(books, "2026-10-03", "deliver_order", {"order": order, "date": "2026-10-03"})
    _on(books, "2026-10-05", "create_invoice", {"customer": CUSTOMER, "order": order})
    after = _answers(books)
    assert _moved(before, after) == {"cash Oct": {"5100": "60.00"}, "cash Nov": {},
                                     "accrual Oct": {"4100": "200.00", "5100": "60.00"}}
    assert _profit_moved(before, after, "cash Oct") == Decimal("-60.00")

    # 6: a stock invoice counts its cost on its own date and its income as it is paid
    before = after
    stocked = _on(books, "2026-10-05", "create_invoice", {
        "customer": CUSTOMER, "items": [{"item": GADGET, "quantity": "2", "warehouse": WAREHOUSE}]})["data"]["number"]
    _pay(books, "2026-11-05", "100.00", stocked)
    after = _answers(books)
    assert _moved(before, after) == {"cash Oct": {"5100": "60.00"}, "cash Nov": {"4100": "100.00"},
                                     "accrual Oct": {"4100": "200.00", "5100": "60.00"}}
    assert _profit_moved(before, after, "cash Oct") == Decimal("-60.00")
    assert _profit_moved(before, after, "accrual Oct") == Decimal("140.00")

    # 6b: a paid deposit counts nothing until the final takes it
    before = after
    _approve(eng, owner, "add_account", dict(DEPOSITS))
    quote = _on(books, "2026-10-02", "create_estimate", {
        "customer": CUSTOMER, "items": [{"item": "Service", "quantity": "20"}]})["data"]["number"]
    held = _on(books, "2026-10-02", "request_deposit", {
        "estimate": quote, "percent": "20", "account": "2160"})["data"]
    assert held["total"] == "400.00", held
    _pay(books, "2026-10-06", "400.00", held["number"])
    final = _on(books, "2026-10-07", "convert_estimate", {"estimate": quote})["data"]
    assert final["total"] == "1600.00", final
    _pay(books, "2026-11-10", "800.00", final["number"])
    after = _answers(books)
    # the final of 7 Oct takes the deposit: its 400.00 is income that day, the rest as it is paid
    assert _moved(before, after) == {"cash Oct": {"4100": "400.00"}, "cash Nov": {"4100": "800.00"},
                                     "accrual Oct": {"4100": "2000.00"}}
    assert DEPOSIT_WORDS in after["cash Nov"]["text"].split("\n"), after["cash Nov"]

    # 9: a supplier credit counts no cost; the bill's cost counts as it is paid
    before = after
    _approve(eng, owner, "add_item", {"name": "Freight", "price": "100.00", "unit": "each", "kind": "service"})
    purchase = _on(books, "2026-10-01", "create_purchase_order", {
        "supplier": "City Power", "delivery_date": "2026-10-20",
        "lines": [{"item": "Freight", "quantity": "10", "rate": "100.00", "account": "Electricity"}]})
    bill = _on(books, "2026-10-01", "record_bill", {
        "supplier": "City Power", "date": "2026-10-01",
        "lines": [{"item": "Freight", "quantity": "10", "order": purchase["data"]["number"]}]})["data"]["number"]
    _on(books, "2026-10-10", "record_supplier_credit", {
        "bill": bill, "lines": [{"item": "Freight", "quantity": "2"}], "date": "2026-10-10"})
    _on(books, "2026-11-05", "pay_supplier", {"supplier": "City Power", "amount": "800.00", "date": "2026-11-05"})
    after = _answers(books)
    assert _moved(before, after) == {"cash Oct": {}, "cash Nov": {"6200": "800.00"},
                                     "accrual Oct": {"6200": "800.00"}}

    # 12: every dated posting counts on its date, the same on both bases; a refund, a transfer and a tax payment
    # add no row
    before = after
    _on(books, "2026-10-12", "record_expense", {"amount": "50.00", "account": "6300", "date": "2026-10-12"})
    _on(books, "2026-10-13", "record_journal", {"date": "2026-10-13", "lines": [
        {"account": "6100", "debit": "25.00"}, {"account": CASH, "credit": "25.00"}]})
    _on(books, "2026-10-14", "record_stock_count", {
        "lines": [{"item": GADGET, "warehouse": WAREHOUSE, "counted": "6"}], "date": "2026-10-14"})
    _on(books, "2026-10-14", "write_off_stock", {
        "item": GADGET, "quantity": "1", "warehouse": WAREHOUSE, "reason": "damaged in handling",
        "date": "2026-10-14"})
    _card_paid_then_charged_back(books, monkeypatch)
    _on(books, "2026-10-15", "record_sales_return", {
        "delivery": returned, "items": [{"item": GADGET, "quantity": "1"}], "date": "2026-10-15"})
    after = _answers(books)
    dated = {"5100": "-30.00", "5200": "-30.00", "5210": "30.00", "6100": "25.00", "6300": "50.00",
             "6310": "12.00", "6320": "20.00"}
    assert _moved(before, after) == {"cash Oct": dated, "cash Nov": {}, "accrual Oct": dated}

    before = after
    _on(books, "2026-10-15", "record_payment", {"customer": "Hooli", "amount": "40.00", "date": "2026-10-15"})
    _on(books, "2026-10-16", "refund_customer", {"customer": "Hooli", "amount": "40.00", "date": "2026-10-16"})
    _approve(eng, owner, "add_cash_account", {})
    _on(books, "2026-10-17", "record_transfer", {
        "amount": "100.00", "source": CASH, "destination": "1110", "date": "2026-10-17"})
    _approve(eng, owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "10"})
    _on(books, "2026-10-18", "record_tax_payment", {
        "tax": "VAT", "amount": "10.00", "account": CASH, "date": "2026-10-18"})
    after = _answers(books)
    assert _moved(before, after) == {"cash Oct": {}, "cash Nov": {}, "accrual Oct": {}}

    # 16b: the opening payment's note shows in its own period only
    assert OPENING_NOTE in after["cash Oct"]["text"].split("\n"), after["cash Oct"]["text"]
    assert OPENING_NOTE not in after["cash Nov"]["text"], after["cash Nov"]["text"]
    assert after["cash Nov"]["data"]["rows"], after["cash Nov"]

    # the whole ledger is told: the change of money is the profit and every amount left out, to the cent
    for name in ("cash Oct", "cash Nov"):
        data = after[name]["data"]
        assert data["difference"] == "0.00", data
        assert Decimal(data["money_change"]) == Decimal(data["profit"]) + sum(
            (Decimal(x["amount"]) for x in data["left_out"]), Decimal(0)), data
        assert "is not explained" not in after[name]["text"], after[name]["text"]

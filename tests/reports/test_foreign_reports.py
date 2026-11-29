"""Reports total books money.

USD books. Berlin Dental owes an invoice of 800.00 EUR at 1.085 (868.00 USD); Acme Corporation an invoice of
850.00 USD. Berlin Supplier is owed a bill of 500.00 EUR at 1.085 (542.50 USD); City Power a bill of 100.00 USD.
The read services name each row's currency and give its books figure; the reports add books figures only, and
name a foreign document's own figure beside its books figure.
"""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import call_service

TODAY = "2026-11-15"
DAY = "2026-11-05"


def _approve(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _new_books(monkeypatch, tmp_path, currency):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    eng = empty_books()
    setup.create_own_books(eng)
    db.mark_demo(eng, db.EVAL_MARK)
    owner = door.person(eng)
    _approve(eng, owner, "set_up_company", {
        "name": "Foreign Reports Co", "currency": currency, "fiscal_year_start_month": 1, "date_order": "MDY",
        "time_zone": "UTC", "books_start": "2025-01-01"})
    return eng, owner


def _bill(eng, owner, supplier, amount, currency):
    return _approve(eng, owner, "record_bill", {
        "supplier": supplier, "lines": [{"account": "Electricity", "amount": amount}],
        "date": DAY, "currency": currency})["data"]["number"]


@pytest.fixture
def books(monkeypatch, tmp_path):
    eng, owner = _new_books(monkeypatch, tmp_path, "USD")
    try:
        for action, fields in (("add_customer", {"name": "Berlin Dental"}),
                               ("add_customer", {"name": "Acme Corporation"}),
                               ("add_supplier", {"name": "Berlin Supplier"}),
                               ("add_supplier", {"name": "City Power"}),
                               ("add_item", {"name": "Checkup", "price": "50.00"}),
                               ("set_exchange_rate", {"currency": "EUR", "rate": "1.085", "date": DAY})):
            _approve(eng, owner, action, fields)
        monkeypatch.setenv("ERPCLAW_TODAY", DAY)
        numbers = {
            "eur_invoice": _approve(eng, owner, "create_invoice", {
                "customer": "Berlin Dental", "items": [{"item": "Checkup", "quantity": "1", "rate": "800.00"}],
                "currency": "EUR"})["data"]["number"],
            "usd_invoice": _approve(eng, owner, "create_invoice", {
                "customer": "Acme Corporation",
                "items": [{"item": "Checkup", "quantity": "17"}]})["data"]["number"]}
        monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
        numbers["eur_bill"] = _bill(eng, owner, "Berlin Supplier", "500.00", "EUR")
        numbers["usd_bill"] = _bill(eng, owner, "City Power", "100.00", "USD")
        yield eng, owner, numbers
    finally:
        drop_everything(eng)
        eng.dispose()


def _service(eng, name, args):
    with eng.connect() as conn:
        return call_service(company_ctx(conn), "reports", name, args)


def _report(eng, owner, **fields):
    res = door.act(eng, "get_report", fields, owner)
    assert res["kind"] == "read", res
    return res


def test_open_invoices_service_names_each_rows_currency_and_books_figure(books):
    """An open invoice row says its currency, its own open amount and its books open amount."""
    eng, _, numbers = books
    by = {r["invoice"]: r for r in _service(eng, "sales.open_invoices", {"as_of": TODAY})["invoices"]}
    eur, usd = by[numbers["eur_invoice"]], by[numbers["usd_invoice"]]
    assert (eur["currency"], eur["outstanding"], eur["functional_outstanding"]) == ("EUR", "800.00", "868.00")
    assert (usd["currency"], usd["outstanding"], usd["functional_outstanding"]) == ("USD", "850.00", "850.00")


def test_income_service_rows_are_books_money(books):
    """Income per customer adds books totals, and names the books currency."""
    eng, _, _ = books
    rows = _service(eng, "sales.income_by_customer", {"start": "2026-01-01", "end": "2026-12-31"})["rows"]
    by = {r["customer"]: r for r in rows}
    assert (by["Berlin Dental"]["invoiced"], by["Berlin Dental"]["currency"]) == ("868.00", "USD")
    assert (by["Acme Corporation"]["invoiced"], by["Acme Corporation"]["currency"]) == ("850.00", "USD")


def test_aged_receivables_totals_books_money(books):
    """The receivables total is what the receivable account holds: 868.00 + 850.00."""
    eng, owner, numbers = books
    res = _report(eng, owner, report="aged_receivables")
    data = res["data"]
    assert (data["currency"], data["total"], data["buckets"]["current"]) == ("USD", "1718.00", "1718.00")
    by = {r["invoice"]: r for r in data["rows"]}
    eur, usd = by[numbers["eur_invoice"]], by[numbers["usd_invoice"]]
    assert (eur["outstanding"], eur["transaction_currency"], eur["transaction_outstanding"]) == (
        "868.00", "EUR", "800.00")
    assert usd["outstanding"] == "850.00" and "transaction_currency" not in usd
    assert data["subtotals"][0] == {"customer": "Acme Corporation", "total": "850.00",
                                    "buckets": {"current": "850.00", "1_30": "0", "31_60": "0", "61_90": "0",
                                                "over_90": "0"}}
    assert data["subtotals"][1]["total"] == "868.00"
    assert res["text"].startswith("1,718.00 owed at 15 Nov 2026: 1,718.00 current."), res["text"]
    assert "868.00 (800.00 EUR)" in res["text"], res["text"]
    assert res["amounts"][0] == {"what": "total", "of": "owed", "value": "1718.00", "currency": "USD"}
    receivable = door.act(eng, "get_report", {"report": "account_balances", "account": "1200"}, owner)
    assert receivable["data"]["rows"][0]["balance"] == data["total"]


def test_income_by_customer_ranks_and_totals_books_money(books):
    """868.00 from Berlin Dental ranks above 850.00 from Acme; the total is the income the books hold."""
    eng, owner, _ = books
    res = _report(eng, owner, report="income_by_customer", period={"kind": "year", "year": 2026})
    data = res["data"]
    assert (data["currency"], data["total"]) == ("USD", "1718.00")
    assert [(r["customer"], r["invoiced"], r["net"]) for r in data["rows"]] == [
        ("Berlin Dental", "868.00", "868.00"), ("Acme Corporation", "850.00", "850.00")]
    assert res["text"].startswith(
        "1,718.00 income in 2026 from 2 customers; best is Berlin Dental at 868.00."), res["text"]
    pnl = _report(eng, owner, report="profit_and_loss", period={"kind": "year", "year": 2026})
    income = next(a for a in pnl["amounts"] if (a["what"], a["of"]) == ("total", "income"))
    assert income["value"] == data["total"]


def test_aged_payables_totals_books_money(books):
    """The payables total is what the payable account holds: 542.50 + 100.00."""
    eng, owner, numbers = books
    res = _report(eng, owner, report="aged_payables")
    data = res["data"]
    assert (data["currency"], data["total"], data["buckets"]["current"]) == ("USD", "642.50", "642.50")
    by = {r["bill"]: r for r in data["rows"]}
    eur, usd = by[numbers["eur_bill"]], by[numbers["usd_bill"]]
    assert (eur["outstanding"], eur["transaction_currency"], eur["transaction_outstanding"]) == (
        "542.50", "EUR", "500.00")
    assert usd == {"supplier": "City Power", "bill": numbers["usd_bill"], "source_type": "supplier_bill",
                   "due_date": usd["due_date"], "posting_date": DAY, "age_days": usd["age_days"],
                   "outstanding": "100.00", "bucket": "current"}
    assert data["subtotals"] == [{"supplier": "Berlin Supplier", "total": "542.50"},
                                 {"supplier": "City Power", "total": "100.00"}]
    assert res["text"].startswith("642.50 owed at 15 Nov 2026: 642.50 current."), res["text"]
    assert f"{numbers['eur_bill']} Berlin Supplier  542.50 (500.00 EUR) " in res["text"], res["text"]
    payable = door.act(eng, "get_report", {"report": "account_balances", "account": "2100"}, owner)
    assert payable["data"]["rows"][0]["balance"] == data["total"]


@pytest.fixture
def yen_books(monkeypatch, tmp_path):
    """JPY books (no minor unit): a bill of 100.50 USD at 150, 15,075 JPY in the books."""
    eng, owner = _new_books(monkeypatch, tmp_path, "JPY")
    try:
        _approve(eng, owner, "add_supplier", {"name": "Berlin Supplier"})
        _approve(eng, owner, "set_exchange_rate", {"currency": "USD", "rate": "150", "date": DAY})
        yield eng, owner, _bill(eng, owner, "Berlin Supplier", "100.50", "USD")
    finally:
        drop_everything(eng)
        eng.dispose()


def test_aged_payables_on_zero_scale_books_shows_the_books_amount(yen_books):
    """The 100.50 USD bill is owed as 15,075 JPY, not as the foreign figure rounded to 101."""
    eng, owner, number = yen_books
    res = _report(eng, owner, report="aged_payables")
    data = res["data"]
    assert (data["currency"], data["total"]) == ("JPY", "15075")
    [row] = data["rows"]
    assert (row["bill"], row["outstanding"], row["transaction_currency"], row["transaction_outstanding"]) == (
        number, "15075", "USD", "100.50")
    assert res["text"].startswith("15,075 owed at 15 Nov 2026: 15,075 current."), res["text"]
    assert "15,075 (100.50 USD)" in res["text"], res["text"]

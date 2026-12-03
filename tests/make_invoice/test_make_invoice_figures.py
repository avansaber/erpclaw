"""Opening invoices in the figures: counted as receivables and aged by their file due dates, left out of the
sales figures."""
from __future__ import annotations

from datetime import date

import pytest

from erpclaw_core import door

from make_books import Books, books, play  # books: the fixture


@pytest.fixture
def open3(books: Books, monkeypatch):
    books.customer("Acme Corporation", "billing@acme.example")
    books.customer("Hooli", "payables@hooli.example")
    books.item("Fitting Service", "90.00")
    books.opening_account()
    books.plant(monkeypatch)
    _, out = books.make([
        {"customer_id": books.ids["Acme Corporation"], "due_date": "2026-01-17",
         "lines": [{"amount": "1200.00"}],
         "opening": {"original_date": "2025-12-18", "old_number": "QB-101"}},
        {"customer_id": books.ids["Hooli"], "due_date": "2025-12-20",
         "lines": [{"amount": "450.00"}],
         "opening": {"original_date": "2025-11-20", "old_number": "QB-102"}},
        {"customer_id": books.ids["Acme Corporation"], "due_date": "2026-01-27",
         "lines": [{"amount": "800.50"}],
         "opening": {"original_date": "2025-12-28", "old_number": "QB-103"}}])
    assert out.status == "committed", out.text
    return books


def test_open_invoices_and_receivables_count_them(open3: Books):
    listed = door.act(open3.engine, "list_invoices", {"status": "open"}, open3.owner)
    assert listed["kind"] == "read", listed
    assert listed["data"]["count"] == 3, listed
    assert "2,450.50 USD" in listed["text"], listed["text"]
    metric = door.act(open3.engine, "get_metric", {"metric": "receivables"}, open3.owner)
    assert metric["kind"] == "read", metric
    assert metric["data"]["value"] == "2450.50", metric
    assert [(r["name"], r["value"]) for r in metric["data"]["rows"]] == [
        ("Acme Corporation", "2000.50"), ("Hooli", "450.00")]


def test_aged_receivables_buckets_by_the_file_due_dates(open3: Books):
    res = door.act(open3.engine, "get_report",
                   {"report": "aged_receivables", "as_of": "2026-02-15"}, open3.owner)
    assert res["kind"] == "read", res
    assert res["data"]["total"] == "2450.50", res
    assert res["data"]["buckets"] == {"current": "0", "1_30": "2000.50", "31_60": "450.00",
                                      "61_90": "0", "over_90": "0"}, res["data"]["buckets"]
    rows = {(r["invoice"], r["outstanding"], r["bucket"], r["age_days"],
             r["old_number"], r["original_date"]) for r in res["data"]["rows"]}
    assert rows == {("INV-2026-00001", "1200.00", "1_30", 29, "QB-101", "2025-12-18"),
                    ("INV-2026-00002", "450.00", "31_60", 57, "QB-102", "2025-11-20"),
                    ("INV-2026-00003", "800.50", "1_30", 19, "QB-103", "2025-12-28")}, res["data"]["rows"]
    assert "INV-2026-00002 (old QB-102, dated 20 Nov 2025)" in res["text"], res["text"]


def test_payment_against_an_opening_invoice(open3: Books):
    play(open3.engine, open3.owner, "record_payment",
         {"customer": "Hooli", "amount": "450.00", "invoice": "INV-2026-00002"}, "2026-02-15",
         open3.monkeypatch)
    metric = door.act(open3.engine, "get_metric", {"metric": "receivables"}, open3.owner)
    assert metric["data"]["value"] == "2000.50", metric
    res = door.act(open3.engine, "get_report",
                   {"report": "aged_receivables", "as_of": "2026-02-15"}, open3.owner)
    assert res["data"]["total"] == "2000.50", res


def test_sales_figures_leave_them_out(open3: Books):
    year = {"kind": "from_to", "start": "2026-01-01", "end": "2026-12-31"}
    sales = door.act(open3.engine, "get_metric", {"metric": "sales", "period": dict(year)}, open3.owner)
    assert sales["kind"] == "read", sales
    assert sales["data"]["value"] in (None, "0.00"), sales
    top = door.act(open3.engine, "get_metric", {"metric": "top_customers", "period": dict(year)}, open3.owner)
    assert top["data"]["value"] in (None, "0.00"), top
    count = door.act(open3.engine, "get_metric", {"metric": "invoice_count", "period": dict(year)}, open3.owner)
    assert count["data"]["value"] in (None, "0.00"), count
    income = door.act(open3.engine, "get_report",
                      {"report": "income_by_customer",
                       "period": {"kind": "year", "year": 2026}}, open3.owner)
    assert income["kind"] == "read", income
    assert income["data"]["rows"] == [], income
    play(open3.engine, open3.owner, "create_invoice",
         {"customer": "Hooli", "items": [{"item": "Fitting Service", "quantity": "1"}]}, None,
         open3.monkeypatch)
    sales = door.act(open3.engine, "get_metric", {"metric": "sales", "period": dict(year)}, open3.owner)
    assert sales["data"]["value"] == "90.00", sales
    count = door.act(open3.engine, "get_metric", {"metric": "invoice_count", "period": dict(year)}, open3.owner)
    assert count["data"]["value"] == "1", count
    income = door.act(open3.engine, "get_report",
                      {"report": "income_by_customer",
                       "period": {"kind": "year", "year": 2026}}, open3.owner)
    assert [(r["customer"], r["invoiced"]) for r in income["data"]["rows"]] == [("Hooli", "90.00")], income


def test_open_count_and_reminders_count_them(open3: Books):
    count = door.act(open3.engine, "get_metric", {"metric": "open_invoice_count"}, open3.owner)
    assert count["kind"] == "read", count
    assert count["data"]["value"] == "3", count
    play(open3.engine, open3.owner, "set_reminder_plan", {"steps": [7, 30]}, None, open3.monkeypatch)
    due = door.act(open3.engine, "list_due_reminders", {"date": "2026-02-15"}, open3.owner)
    assert due["kind"] == "read", due
    assert "INV-2026-00002" in [r["invoice"] for r in due["data"]["rows"]], due

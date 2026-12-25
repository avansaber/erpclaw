"""The job cost report says how much its customer was invoiced on lines that carry no job, and adds none of it
to the job's own figures."""
from __future__ import annotations

import pytest

from test_projects_time import Books

PERIOD = {"kind": "from_to", "start": "2026-01-01", "end": "2026-12-31"}
TERMS = {"customer": "Renee Alcott", "bill_rate": "120.00", "cost_rate": "40.00", "income_account": "4200"}


@pytest.fixture
def books(base_books):
    books = Books(base_books)
    books.start_projects()
    books.play("add_customer", name="Renee Alcott")
    books.play("add_item", name="Design Hours", price="100.00", unit="hour", kind="service")
    books.play("add_project", name="Cabin Build", **TERMS)
    books.play("add_project", name="Garden Wall", **TERMS)
    return books


def _invoice(books, *lines) -> str:
    items = [{"item": "Design Hours", "quantity": qty, "rate": "100.00",
              **({"dimensions": {"Project": job}} if job else {})} for qty, job in lines]
    return books.play("create_invoice", customer="Renee Alcott", items=items)["data"]["number"]


def test_lines_without_a_job_are_named_and_added_to_nothing(books):
    first = _invoice(books, ("64", None))  # 6,400.00 on no job
    books.play("create_credit_note", invoice=first, items=[{"item": "Design Hours", "quantity": "4"}])  # 400.00 back
    second = _invoice(books, ("9", "Cabin Build"), ("2.5", None))  # 900.00 on the job, 250.00 on none
    _invoice(books, ("3", "Garden Wall"))  # another job
    whole = _invoice(books, ("0.8", None))  # 80.00 on none, credited in full
    books.play("create_credit_note", invoice=whole, everything=True)
    out = books.act("get_report", report="project_job_cost", project="Cabin Build", period=PERIOD)
    assert out["kind"] == "read", out
    row = out["data"]["rows"][0]
    assert row["income"] == "900.00"
    assert row["without_job"] == {"customer": "Renee Alcott", "invoices": [first, second], "total": "6250.00"}
    assert (f"2 invoices of Renee Alcott have lines without a job: {first}, {second}, 6,250.00 before tax. "
            "They are not in these figures.") in out["text"]
    assert ("row", "PRJ-2026-00001 lines without a job", "6250.00") in [
        (a["what"], a["of"], a["value"]) for a in out["amounts"]]


def test_a_job_with_no_such_lines_reads_as_before(books):
    _invoice(books, ("9", "Cabin Build"))
    row = books.read("get_report", report="project_job_cost", project="Cabin Build", period=PERIOD)["rows"][0]
    assert "without_job" not in row


def test_a_deposit_and_the_line_that_takes_it_off_are_no_lines_without_a_job(books):
    books.play("add_account", name="Customer Deposits", parent="2000", number="2160")
    quote = books.play("create_estimate", customer="Renee Alcott",
                       items=[{"item": "Design Hours", "quantity": "10"}])["data"]["number"]  # 1,000.00
    books.play("request_deposit", estimate=quote, account="2160", percent="20")  # 200.00 on no job
    on_job = _invoice(books, ("9", "Cabin Build"))
    row = books.read("get_report", report="project_job_cost", project="Cabin Build", period=PERIOD)["rows"][0]
    assert row["income"] == "900.00"
    assert "without_job" not in row
    final = books.play("convert_estimate", estimate=quote)["data"]["number"]  # 1,000.00 less the 200.00 deposit
    row = books.read("get_report", report="project_job_cost", project="Cabin Build", period=PERIOD)["rows"][0]
    assert row["without_job"] == {"customer": "Renee Alcott", "invoices": [final], "total": "1000.00"}, on_job

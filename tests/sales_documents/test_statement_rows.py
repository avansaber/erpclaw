"""The statement rows read: discounts granted after submit and hand opening items ride along with the
invoices, in the figures the statement shows.
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

from erpclaw_core.plugins import call_service
from erpclaw_sales_documents.statements import CustomerStatement, get_customer_statement

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sales_stock"))
from sales_books import Books  # noqa: E402


def _books(engine) -> Books:
    b = Books(engine, "Statement Rows Co")
    b.warehouse("Main Warehouse", b.stock_account("1131", "Raw Materials"), default=True)
    b.customer("Acme Corporation")
    b.item("Widget", "20.00")
    b.receive("Widget", "Main Warehouse", "100", "10.00", date(2026, 1, 1))
    return b


def test_statement_rows_include_discounts_and_openings(engine):
    b = _books(engine)
    _, made = b.run("create_invoice", customer="Acme Corporation",
                    items=[{"item": "Widget", "quantity": "5"}])
    assert made.status == "committed", made.text
    number = made.data["number"]
    _, discounted = b.run("apply_invoice_discount", invoice=number, amount="10.00")
    assert discounted.status == "committed", discounted.text
    _, opening = b.run("record_opening_position",
                       customer_lines=[{"customer": "Acme Corporation", "amount": "200.00",
                                        "old_reference": "OLD-1"}])
    assert opening.status == "committed", opening.text
    with b.engine.connect() as conn:
        ctx = b.ctx(conn)
        rows = call_service(ctx, "sales_documents", "sales.statement_rows",
                            {"customer_id": b.ids["Acme Corporation"], "to_date": "2026-12-31",
                             "include_paid": True})
        statement = get_customer_statement(
            ctx, CustomerStatement(customer="Acme Corporation", from_date=date(2026, 1, 1),
                                   to=date(2026, 12, 31)))
    assert [(r["number"], r["amount"]) for r in rows["invoices"]] == [(number, "100.00")]
    assert [(r["number"], r["amount"]) for r in rows["discounts"]] == [(number, "10.00")]
    assert [(r["number"], r["amount"]) for r in rows["openings"]] == [("OLD-1", "200.00")]
    assert rows["from_date"] <= "2026-01-01"
    # the built statement: the hand opening and the discount ride along to the closing figure
    assert statement.data["opening"] == "200.00"  # the hand opening stands before the from date
    assert statement.data["invoiced"] == "100.00"
    assert statement.data["discounts"] == "10.00"
    assert statement.data["closing"] == "290.00"
    # the hand opening stands in the opening figure; the rows in the dates are the invoice and its discount
    assert sorted(r["number"] for r in statement.data["rows"]) == [number, number]

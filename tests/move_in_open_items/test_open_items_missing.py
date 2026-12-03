"""Missing parties: the tick adds them with a warning; without it they refuse by row."""
from __future__ import annotations

from erpclaw_core import masters
from erpclaw_core.common import company_ctx

from open_items_helpers import (BILL_MAP, BILLS, INVOICE_MAP, INVOICES, approve, batches,
                                books_amounts, figures, hold_csv, ledger_lines, prepare, propose, refuse,
                                run)

NEWCOMERS_CSV = ("Cust,Old,Orig,Due,Amt\n"
                 "Newcomer Ltd,QB-201,2025-12-10,2026-01-09,700.00\n"
                 "Established Inc,QB-202,2025-12-11,2026-01-10,330.25\n")


def _args(**over):
    args = {"file": "new.csv", "source": "spreadsheet", "column_map": dict(INVOICE_MAP)}
    args.update(over)
    return args


def test_tick_adds_two_customers_with_warnings(engine):
    prepare(engine)
    hold_csv(engine, "owner", "new.csv", NEWCOMERS_CSV.encode())
    card = propose(engine, INVOICES, _args(create_missing=True))
    assert card.status == "card", card.text
    shown = card.card
    assert figures(shown)["Total"] == ["1030.25"]
    assert books_amounts(shown) == ["700.00", "700.00", "330.25", "330.25"]
    assert shown["warnings"] == [
        "Newcomer Ltd is not a customer yet; approving this card adds it as one.",
        "Established Inc is not a customer yet; approving this card adds it as one."]
    assert "1200 Accounts Receivable — Newcomer Ltd: debit" in shown["books"][0]
    out = approve(engine, card)
    assert out.status == "committed", out.text
    assert out.data["batch"] == 1
    assert out.data["count"] == 2
    assert out.data["total"] == "1030.25"
    with engine.connect() as conn:
        names = {row["name"] for row in masters.customers(company_ctx(conn))}
    assert {"Newcomer Ltd", "Established Inc"} <= names
    assert ledger_lines(engine)[-4:] == [
        {"account": "1200", "name": "Accounts Receivable", "side": "debit",
         "amount": "700.00", "party": "Newcomer Ltd"},
        {"account": "1910", "name": "Temporary Opening", "side": "credit", "amount": "700.00"},
        {"account": "1200", "name": "Accounts Receivable", "side": "debit",
         "amount": "330.25", "party": "Established Inc"},
        {"account": "1910", "name": "Temporary Opening", "side": "credit", "amount": "330.25"},
    ]
    found = batches(engine)
    assert len(found) == 1
    assert [row["old_ref"] for row in found[0]["rows"]] == ["QB-201", "QB-202"]


def test_unknown_customer_without_tick_refuses_and_stores_nothing(engine):
    prepare(engine)
    hold_csv(engine, "owner", "ghost.csv", ("Cust,Old,Orig,Due,Amt\n"
                                           "Ghost Company,QB-209,2025-12-10,2026-01-09,100.00\n"
                                           ).encode())
    caught = refuse(engine, INVOICES, _args(file="ghost.csv"))
    assert caught.code == "import_row"
    assert caught.message == "Row 2: I can't find a customer called 'Ghost Company'."
    assert batches(engine) == []


def test_ambiguous_customer_refuses_with_and_without_tick(engine):
    prepare(engine)
    run(engine, "add_customer", {"name": "Northwind Retail"})
    run(engine, "add_customer", {"name": "Northwind Traders"})
    hold_csv(engine, "owner", "ambig.csv", ("Cust,Old,Orig,Due,Amt\n"
                                           "Northwind,QB-210,2025-12-10,2026-01-09,100.00\n"
                                           ).encode())
    for extra in ({}, {"create_missing": True}):
        caught = refuse(engine, INVOICES, _args(file="ambig.csv", **extra))
        assert caught.code == "import_row"
        assert caught.message == ("Row 2: More than one customer matches 'Northwind': "
                                  "Northwind Retail, Northwind Traders. Which one?")
    assert batches(engine) == []


def test_tick_adds_a_supplier_with_a_warning(engine):
    prepare(engine)
    hold_csv(engine, "owner", "sup.csv", ("supplier,old_number,original_date,due_date,open_amount\n"
                                         "Fresh Parts,B-801,2025-12-10,2026-01-09,410.00\n").encode())
    args = {"file": "sup.csv", "source": "spreadsheet", "column_map": dict(BILL_MAP),
            "create_missing": True}
    card = propose(engine, BILLS, args)
    assert card.status == "card", card.text
    assert card.card["warnings"] == [
        "Fresh Parts is not a supplier yet; approving this card adds it as one."]
    out = approve(engine, card)
    assert out.status == "committed", out.text
    with engine.connect() as conn:
        names = {row["name"] for row in masters.suppliers(company_ctx(conn))}
    assert "Fresh Parts" in names
    assert ledger_lines(engine)[-2:] == [
        {"account": "1910", "name": "Temporary Opening", "side": "debit", "amount": "410.00"},
        {"account": "2100", "name": "Accounts Payable", "side": "credit",
         "amount": "410.00", "party": "Fresh Parts"},
    ]


def test_unknown_supplier_without_tick_refuses(engine):
    prepare(engine)
    hold_csv(engine, "owner", "sup.csv", ("supplier,old_number,original_date,due_date,open_amount\n"
                                         "Ghost Parts,B-802,2025-12-10,2026-01-09,410.00\n").encode())
    args = {"file": "sup.csv", "source": "spreadsheet", "column_map": dict(BILL_MAP)}
    caught = refuse(engine, BILLS, args)
    assert caught.code == "import_row"
    assert caught.message == "Row 2: I can't find a supplier called 'Ghost Parts'."
    assert batches(engine) == []


def test_same_newcomer_twice_in_one_file_is_added_once(engine):
    prepare(engine)
    hold_csv(engine, "owner", "twice.csv", ("Cust,Old,Orig,Due,Amt\n"
                                           "Newcomer Ltd,QB-201,2025-12-10,2026-01-09,700.00\n"
                                           "Newcomer Ltd,QB-202,2025-12-11,2026-01-10,330.25\n"
                                           ).encode())
    card = propose(engine, INVOICES, _args(file="twice.csv", create_missing=True))
    assert card.status == "card", card.text
    assert card.card["warnings"] == [
        "Newcomer Ltd is not a customer yet; approving this card adds it as one."]
    out = approve(engine, card)
    assert out.status == "committed", out.text
    with engine.connect() as conn:
        found = [row for row in masters.customers(company_ctx(conn)) if row["name"] == "Newcomer Ltd"]
    assert len(found) == 1
    assert out.data["numbers"][0] != out.data["numbers"][1]

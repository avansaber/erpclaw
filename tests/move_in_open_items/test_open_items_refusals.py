"""Each refusal: bad rows, locked periods, the one-way rule, the sign-off, a switched-off callee."""
from __future__ import annotations

import calendar
from datetime import date

from erpclaw_core import masters
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.setup import books_start

from move_in_support import plant_signoff
from open_items_helpers import (BILL_MAP, BILLS, INVOICE_MAP, INVOICES, INVOICES_CSV, batches,
                                hold_csv, ledger_lines, prepare, propose, refuse, run)


def _args(**over):
    args = {"file": "rows.csv", "source": "spreadsheet", "column_map": dict(INVOICE_MAP)}
    args.update(over)
    return args


def _bill_args(**over):
    args = {"file": "rows.csv", "source": "spreadsheet", "column_map": dict(BILL_MAP)}
    args.update(over)
    return args


def test_negative_and_zero_amounts_refuse(engine):
    prepare(engine)
    hold_csv(engine, "owner", "neg.csv", ("Cust,Old,Orig,Due,Amt\n"
                                         "Hooli,QB-101,2025-12-18,2026-01-17,-80.00\n").encode())
    caught = refuse(engine, INVOICES, _args(file="neg.csv"))
    assert caught.code == "import_row"
    assert caught.message == "Row 2: -80.00 is negative. A negative open amount is a credit; enter it by hand."
    hold_csv(engine, "owner", "zero.csv", ("Cust,Old,Orig,Due,Amt\n"
                                          "Hooli,QB-101,2025-12-18,2026-01-17,0.00\n").encode())
    caught = refuse(engine, INVOICES, _args(file="zero.csv"))
    assert caught.code == "import_row"
    assert caught.message == "Row 2: the open amount is zero; leave the row out."
    assert batches(engine) == []


def test_old_number_twice_in_one_file_refuses(engine):
    prepare(engine)
    hold_csv(engine, "owner", "rows.csv", ("Cust,Old,Orig,Due,Amt\n"
                                          "Hooli,QB-101,2025-12-18,2026-01-17,100.00\n"
                                          "Acme Corporation,QB-101,2025-12-19,2026-01-18,200.00\n"
                                          ).encode())
    caught = refuse(engine, INVOICES, _args())
    assert caught.code == "import_row"
    assert caught.message == "Row 3: QB-101 appears twice in this file."
    assert batches(engine) == []


def test_old_number_twice_for_one_supplier_refuses(engine):
    prepare(engine)
    hold_csv(engine, "owner", "rows.csv",
             ("supplier,old_number,original_date,due_date,open_amount\n"
              "Initech Supply,B-771,2025-12-15,2026-01-14,100.00\n"
              "Initech Supply,B-771,2025-12-16,2026-01-15,200.00\n").encode())
    caught = refuse(engine, BILLS, _bill_args())
    assert caught.code == "import_row"
    assert caught.message == "Row 3: B-771 appears twice for Initech Supply in this file."
    assert batches(engine) == []


def test_other_currency_row_refuses(engine):
    prepare(engine)
    hold_csv(engine, "owner", "eur.csv", ("Cust,Old,Orig,Due,Amt,Cur\n"
                                         "Hooli,QB-101,2025-12-18,2026-01-17,100.00,EUR\n").encode())
    mapping = dict(INVOICE_MAP, Cur="currency")
    caught = refuse(engine, INVOICES, _args(file="eur.csv", column_map=mapping))
    assert caught.code == "import_row"
    assert caught.message == "Row 2: EUR is not the books' currency (USD); enter this open item by hand."
    assert batches(engine) == []


def test_supplier_with_other_currency_refuses(engine):
    prepare(engine)
    with engine.begin() as conn:
        masters.create_party(company_ctx(conn), "supplier", "Euro Parts", currency="EUR")
    hold_csv(engine, "owner", "rows.csv",
             ("supplier,old_number,original_date,due_date,open_amount\n"
              "Euro Parts,B-771,2025-12-15,2026-01-14,100.00\n").encode())
    caught = refuse(engine, BILLS, _bill_args())
    assert caught.code == "import_row"
    assert caught.message == "Row 2: EUR is not the books' currency (USD); enter this open item by hand."
    assert batches(engine) == []


def test_old_number_already_in_the_books_refuses_with_its_row(engine):
    prepare(engine)
    hold_csv(engine, "owner", "first.csv", ("Cust,Old,Orig,Due,Amt\n"
                                           "Hooli,QB-101,2025-12-18,2026-01-17,100.00\n").encode())
    run(engine, INVOICES, _args(file="first.csv"))
    hold_csv(engine, "owner", "second.csv", ("Cust,Old,Orig,Due,Amt\n"
                                            "Acme Corporation,QB-101,2025-12-19,2026-01-18,200.00\n"
                                            ).encode())
    caught = refuse(engine, INVOICES, _args(file="second.csv"))
    assert caught.code == "import_row"
    assert caught.message.startswith("Row 2: QB-101 is already an opening invoice (")


def test_future_original_date_refuses_with_its_row(engine):
    prepare(engine)
    hold_csv(engine, "owner", "rows.csv", ("Cust,Old,Orig,Due,Amt\n"
                                          "Hooli,QB-101,2027-05-01,2027-05-31,100.00\n").encode())
    caught = refuse(engine, INVOICES, _args())
    assert caught.code == "import_row"
    assert caught.message.startswith("Row 2: ")


def test_missing_values_refuse_with_their_row(engine):
    prepare(engine)
    hold_csv(engine, "owner", "rows.csv", ("Cust,Old,Orig,Due,Amt\n"
                                          "Hooli,QB-101,2025-12-18,2026-01-17,\n").encode())
    caught = refuse(engine, INVOICES, _args())
    assert caught.code == "import_row"
    assert caught.message == "Row 2: the open amount is missing."
    hold_csv(engine, "owner", "rows2.csv", ("Cust,Old,Orig,Due,Amt\n"
                                           "Hooli,,2025-12-18,2026-01-17,100.00\n").encode())
    caught = refuse(engine, INVOICES, _args(file="rows2.csv"))
    assert caught.code == "import_row"
    assert caught.message == "Row 2: the old number is missing."


def test_locked_start_refuses_with_the_ledger_code_and_stores_nothing(engine):
    prepare(engine)
    with engine.connect() as conn:
        start = books_start(company_ctx(conn))
    through = date(start.year, start.month, calendar.monthrange(start.year, start.month)[1])
    run(engine, "lock_periods", {"through": through.isoformat()})
    before = ledger_lines(engine)
    hold_csv(engine, "owner", "inv.csv", INVOICES_CSV.encode())
    caught = refuse(engine, INVOICES, _args(file="inv.csv"))
    assert caught.code == "period_closed"
    assert start.isoformat() in caught.message
    assert batches(engine) == []
    assert ledger_lines(engine) == before


def test_hand_customer_position_refuses_the_invoices_file(engine):
    prepare(engine)
    run(engine, "record_opening_position",
        {"bank_lines": [{"amount": "4200.00"}],
         "customer_lines": [{"customer": "Acme Corporation", "amount": "600.00"}]})
    hold_csv(engine, "owner", "inv.csv", INVOICES_CSV.encode())
    caught = refuse(engine, INVOICES, _args(file="inv.csv"))
    assert caught.code == "open_items_by_opening"
    assert caught.message == ("The opening position already holds customer balances; import the rest "
                              "by hand or wipe the books first.")
    assert batches(engine) == []


def test_hand_supplier_position_refuses_the_bills_file(engine):
    prepare(engine)
    run(engine, "record_opening_position",
        {"supplier_lines": [{"supplier": "Initech Supply", "amount": "600.00"}]})
    hold_csv(engine, "owner", "bills.csv",
             ("supplier,old_number,original_date,due_date,open_amount\n"
              "Initech Supply,B-771,2025-12-15,2026-01-14,860.00\n").encode())
    caught = refuse(engine, BILLS, _bill_args(file="bills.csv"))
    assert caught.code == "open_items_by_opening"
    assert caught.message == ("The opening position already holds supplier balances; import the rest "
                              "by hand or wipe the books first.")
    assert batches(engine) == []


def test_hand_position_after_an_invoices_file_goes_in(engine):
    """An invoice that the file left out has no way in by file after the sign-off, so the typed card takes it."""
    prepare(engine)
    hold_csv(engine, "owner", "inv.csv", INVOICES_CSV.encode())
    run(engine, INVOICES, _args(file="inv.csv"))
    card = propose(engine, "record_opening_position",
                   {"customer_lines": [{"customer": "Hooli", "amount": "600.00"}]})
    assert card.status == "card", card.text


def test_signed_off_move_refuses_both_sides(engine):
    prepare(engine)
    plant_signoff(engine, signed_on=date(2026, 2, 15))
    hold_csv(engine, "owner", "inv.csv", INVOICES_CSV.encode())
    caught = refuse(engine, INVOICES, _args(file="inv.csv"))
    assert caught.code == "movein_signed_off"
    assert caught.message == "This move was signed off on 15 Feb 2026; enter a later open item by hand."
    hold_csv(engine, "owner", "bills.csv",
             ("supplier,old_number,original_date,due_date,open_amount\n"
              "Initech Supply,B-771,2025-12-15,2026-01-14,860.00\n").encode())
    caught = refuse(engine, BILLS, _bill_args(file="bills.csv"))
    assert caught.code == "movein_signed_off"


def test_switched_off_sales_reaches_the_card_unchanged(engine, monkeypatch):
    from open_items_helpers import open_items_module

    module = prepare(engine)

    def _off(ctx, caller, name, service_input):
        raise Refusal("The sales app is not enabled in these books.", "plugin_not_enabled")

    monkeypatch.setattr(module, "call_service", _off)
    hold_csv(engine, "owner", "inv.csv", INVOICES_CSV.encode())
    caught = refuse(engine, INVOICES, _args(file="inv.csv"))
    assert caught.code == "plugin_not_enabled"
    assert caught.message == "The sales app is not enabled in these books."
    assert open_items_module() is module

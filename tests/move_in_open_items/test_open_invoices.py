"""Open invoices from a file: the card, the commit, the batch, staleness, long files."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import masters
from erpclaw_core.common import company_ctx
from erpclaw_core.setup import books_start
from erpclaw_sales import tables as sales_tables

from open_items_helpers import (INVOICE_MAP, INVOICES, INVOICES_CSV, approve, batches, books_amounts,
                                figures, filled_pairs, hold_csv, ledger_lines, oldest_batch, prepare,
                                propose, refuse, run)


def _args(**over):
    args = {"file": "inv.csv", "source": "spreadsheet", "column_map": dict(INVOICE_MAP)}
    args.update(over)
    return args


def test_three_invoices_card_commit_ledger_and_batch(engine):
    prepare(engine)
    hold_csv(engine, "owner", "inv.csv", INVOICES_CSV.encode())
    card = propose(engine, INVOICES, _args())
    assert card.status == "card", card.text
    shown = card.card
    assert figures(shown)["Total"] == ["2450.50"]
    assert figures(shown)["Row 2"] == ["1200.00"]
    assert figures(shown)["Row 3"] == ["450.00"]
    assert figures(shown)["Row 4"] == ["800.50"]
    assert books_amounts(shown) == ["1200.00", "1200.00", "450.00", "450.00", "800.50", "800.50"]
    assert filled_pairs(shown) == [("date_format", "%Y-%m-%d")]
    lines = dict(shown["lines"])
    assert "Acme Corporation, QB-101 of 18 Dec 2025, due 17 Jan 2026" in lines["Row 2"]
    assert "Hooli, QB-102 of 20 Nov 2025, due 20 Dec 2025" in lines["Row 3"]
    with engine.connect() as conn:
        start = books_start(company_ctx(conn))
    assert lines["Posts"] == (f"Each invoice posts on {start.day} {start:%b %Y}, when these books "
                              "start, against 1910 Temporary Opening, and keeps its own date, due "
                              "date and old number.")
    assert shown["warnings"] == []
    out = approve(engine, card)
    assert out.status == "committed", out.text
    assert out.data["batch"] == 1
    assert out.data["count"] == 3
    assert out.data["total"] == "2450.50"
    numbers = out.data["numbers"]
    assert len(numbers) == 3
    assert out.text == (f"Imported 3 open invoices from inv.csv as batch 1: {numbers[0]} to "
                        f"{numbers[2]}, 2450.50 USD.")
    tails = [int(number.rsplit("-", 1)[1]) for number in numbers]
    assert tails == [tails[0], tails[0] + 1, tails[0] + 2]
    assert all(number.startswith("INV-") for number in numbers)
    tail = ledger_lines(engine)[-6:]
    assert tail == [
        {"account": "1200", "name": "Accounts Receivable", "side": "debit",
         "amount": "1200.00", "party": "Acme Corporation"},
        {"account": "1910", "name": "Temporary Opening", "side": "credit", "amount": "1200.00"},
        {"account": "1200", "name": "Accounts Receivable", "side": "debit",
         "amount": "450.00", "party": "Hooli"},
        {"account": "1910", "name": "Temporary Opening", "side": "credit", "amount": "450.00"},
        {"account": "1200", "name": "Accounts Receivable", "side": "debit",
         "amount": "800.50", "party": "Acme Corporation"},
        {"account": "1910", "name": "Temporary Opening", "side": "credit", "amount": "800.50"},
    ]
    found = batches(engine)
    assert len(found) == 1
    batch = found[0]
    assert (batch["number"], batch["kind"], batch["file_name"], batch["source"],
            batch["row_count"], batch["total"], batch["state"]) == \
        (1, "open_invoices", "inv.csv", "spreadsheet", 3, "2450.50", "committed")
    assert [(row["row_no"], row["old_ref"], row["local_kind"], row["label"]) for row in batch["rows"]] == [
        (2, "QB-101", "invoice", numbers[0]),
        (3, "QB-102", "invoice", numbers[1]),
        (4, "QB-103", "invoice", numbers[2])]
    assert all(row["local_id"] for row in batch["rows"])
    assert batch["operation_key"]
    oldest = oldest_batch(engine, "open_invoices")
    assert oldest is not None and oldest["number"] == 1
    assert oldest["file_name"] == "inv.csv" and oldest["total"] == "2450.50"
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        made = list(conn.execute(select(sales_tables.invoice).where(
            sales_tables.invoice.c.company_id == ctx.company_id,
            sales_tables.invoice.c.number.in_(numbers)).order_by(
                sales_tables.invoice.c.number)).mappings())
    assert [(row["old_number"], row["original_date"], row["posting_date"], row["made_by"],
             row["opening"]) for row in made] == [
        ("QB-101", date(2025, 12, 18), start, "move_in", True),
        ("QB-102", date(2025, 11, 20), start, "move_in", True),
        ("QB-103", date(2025, 12, 28), start, "move_in", True)]
    assert [row["due_date"] for row in made] == [date(2026, 1, 17), date(2025, 12, 20),
                                                date(2026, 1, 27)]


def test_same_bytes_refuse_as_imported(engine):
    prepare(engine)
    hold_csv(engine, "owner", "inv.csv", INVOICES_CSV.encode())
    run(engine, INVOICES, _args())
    hold_csv(engine, "owner", "again.csv", INVOICES_CSV.encode())
    caught = refuse(engine, INVOICES, _args(file="again.csv"))
    assert caught.code == "file_already_imported"
    assert caught.message == "again.csv was already imported as batch 1."


def test_customer_added_before_approval_makes_newcomer_card_stale(engine):
    from erpclaw_core.plugins import REGISTRY

    prepare(engine)
    hold_csv(engine, "owner", "new.csv", ("Cust,Old,Orig,Due,Amt\n"
                                         "Newcomer Ltd,QB-201,2025-12-10,2026-01-09,700.00\n").encode())
    card = propose(engine, INVOICES, _args(file="new.csv", create_missing=True))
    assert card.status == "card", card.text
    run(engine, "add_customer", {"name": "Unrelated Co"})
    out = approve(engine, card)
    assert out.status == "superseded", (out.status, out.text)
    assert batches(engine) == []
    with engine.connect() as conn:
        names = {row["name"] for row in masters.customers(company_ctx(conn))}
    assert "Newcomer Ltd" not in names
    assert "import_movein_open_invoices" in REGISTRY.contracts


def test_found_party_card_ignores_unrelated_customer(engine):
    prepare(engine)
    hold_csv(engine, "owner", "inv.csv", INVOICES_CSV.encode())
    card = propose(engine, INVOICES, _args())
    assert card.status == "card", card.text
    run(engine, "add_customer", {"name": "Unrelated Co"})
    out = approve(engine, card)
    assert out.status == "committed", (out.status, out.text)


def test_25_rows_sum_the_books_after_row_20(engine):
    prepare(engine)
    body = ["Cust,Old,Orig,Due,Amt"]
    for n in range(25):
        body.append(f"Acme Corporation,QB-{300 + n},2025-12-10,2026-01-09,10.00")
    hold_csv(engine, "owner", "long.csv", ("\n".join(body) + "\n").encode())
    card = propose(engine, INVOICES, _args(file="long.csv"))
    assert card.status == "card", card.text
    shown = card.card
    assert books_amounts(shown) == ["10.00"] * 40 + ["50.00", "50.00"]
    lines = dict(shown["lines"])
    assert lines["More"] == "and 5 more rows"
    assert "Row 21" in lines
    assert "Row 22" not in lines
    assert "(rows 22 to 26)" in shown["books"][-1]
    assert "(rows 22 to 26)" in shown["books"][-2]
    out = approve(engine, card)
    assert out.status == "committed", out.text
    assert out.data == {"batch": 1, "count": 25, "total": "250.00",
                        "numbers": out.data["numbers"]}
    assert len(out.data["numbers"]) == 25


def test_note_and_matching_currency_columns_pass_through(engine):
    prepare(engine)
    hold_csv(engine, "owner", "note.csv", ("Cust,Old,Orig,Due,Amt,Cur,Note\n"
                                          "Hooli,QB-301,2025-12-10,2026-01-09,100.00,USD,"
                                          "December balance\n").encode())
    mapping = dict(INVOICE_MAP, Cur="currency", Note="note")
    card = propose(engine, INVOICES, _args(file="note.csv", column_map=mapping))
    assert card.status == "card", card.text
    out = approve(engine, card)
    assert out.status == "committed", out.text
    assert out.text == (f"Imported 1 open invoice from note.csv as batch 1: "
                        f"{out.data['numbers'][0]}, 100.00 USD.")
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        made = conn.execute(select(sales_tables.invoice).where(
            sales_tables.invoice.c.company_id == ctx.company_id,
            sales_tables.invoice.c.number == out.data["numbers"][0])).mappings().one()
        stored = conn.execute(select(sales_tables.invoice_line).where(
            sales_tables.invoice_line.c.company_id == ctx.company_id,
            sales_tables.invoice_line.c.invoice_id == made["id"])).mappings().one()
    assert stored["note"] == "December balance"
    assert stored["item_id"] is None and stored["account_id"] is not None


def test_missing_due_date_posts_without_a_due_line(engine):
    prepare(engine)
    hold_csv(engine, "owner", "nodue.csv", ("Cust,Old,Orig,Amt\n"
                                           "Hooli,QB-302,2025-12-10,100.00\n").encode())
    mapping = {"Cust": "customer", "Old": "old_number", "Orig": "original_date",
               "Amt": "open_amount"}
    card = propose(engine, INVOICES, _args(file="nodue.csv", column_map=mapping))
    assert card.status == "card", card.text
    lines = dict(card.card["lines"])
    assert lines["Row 2"].endswith("Hooli, QB-302 of 10 Dec 2025")
    out = approve(engine, card)
    assert out.status == "committed", out.text


def test_unknown_map_key_refuses_through_the_contract(engine):
    prepare(engine)
    hold_csv(engine, "owner", "inv.csv", INVOICES_CSV.encode())
    mapping = dict(INVOICE_MAP, Nope="customer")
    del mapping["Cust"]
    caught = refuse(engine, INVOICES, _args(column_map=mapping))
    assert caught.code == "import_map_unknown"
    assert caught.message == "Row 1 has no column Nope; the map names columns that the file lacks."


def test_preview_states_the_files_total_as_approval_amount(engine):
    module = prepare(engine)
    hold_csv(engine, "owner", "inv.csv", INVOICES_CSV.encode())
    with engine.connect() as conn:
        preview = module.preview_import_open_invoices(
            company_ctx(conn), module.ImportOpenInvoices(
                file="inv.csv", source="spreadsheet", column_map=dict(INVOICE_MAP)))
    assert preview.needs.amount == Decimal("2450.50")


def test_state_token_binds_the_files_bytes(engine):
    module = prepare(engine)
    hold_csv(engine, "owner", "one.csv", ("Cust,Old,Orig,Due,Amt\n"
                                         "Hooli,QB-102,2025-11-20,2025-12-20,450.00\n").encode())
    hold_csv(engine, "owner", "two.csv", ("Cust,Old,Orig,Due,Amt\n"
                                         "Hooli,QB-103,2025-11-21,2025-12-21,450.00\n").encode())
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        first = module.preview_import_open_invoices(
            ctx, module.ImportOpenInvoices(
                file="one.csv", source="spreadsheet", column_map=dict(INVOICE_MAP)))
        again = module.preview_import_open_invoices(
            ctx, module.ImportOpenInvoices(
                file="one.csv", source="spreadsheet", column_map=dict(INVOICE_MAP)))
        other = module.preview_import_open_invoices(
            ctx, module.ImportOpenInvoices(
                file="two.csv", source="spreadsheet", column_map=dict(INVOICE_MAP)))
    assert first.state_token == again.state_token
    assert first.state_token != other.state_token


def test_contracts_and_declares_join_by_name():
    from open_items_helpers import open_items_module

    module = open_items_module()
    assert [contract.name for contract in module.CONTRACTS] == [
        "import_movein_open_invoices", "import_movein_open_bills"]
    assert all(contract.effect == "write" for contract in module.CONTRACTS)
    assert all(contract.moves_money for contract in module.CONTRACTS)
    places = module.DECLARES["tool_areas"]
    assert (places["import_movein_open_invoices"].area,
            places["import_movein_open_invoices"].place) == ("move_in", 50)
    assert (places["import_movein_open_bills"].area,
            places["import_movein_open_bills"].place) == ("move_in", 60)
    assert module.DECLARES["uses"] == ["sales.preview_make_invoice?", "sales.make_invoice?",
                                      "purchases.preview_make_bill?", "purchases.make_bill?"]
    assert module.DECLARES["approval_amounts"] == ["import_movein_open_invoices",
                                                  "import_movein_open_bills"]

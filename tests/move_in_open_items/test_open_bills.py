"""Open bills from a file: the card, the commit, the ledger, per-supplier old numbers."""
from __future__ import annotations

from datetime import date

from sqlalchemy import select

from erpclaw_core.common import company_ctx
from erpclaw_core.setup import books_start
from erpclaw_purchases import tables as purchase_tables

from open_items_helpers import (BILL_MAP, BILLS, BILLS_CSV, approve, batches, books_amounts, figures,
                                filled_pairs, hold_csv, ledger_lines, oldest_batch, prepare, propose, run)


def _args(**over):
    args = {"file": "bills.csv", "source": "spreadsheet", "column_map": dict(BILL_MAP)}
    args.update(over)
    return args


def test_two_bills_card_commit_ledger_and_batch(engine):
    prepare(engine)
    hold_csv(engine, "owner", "bills.csv", BILLS_CSV.encode())
    card = propose(engine, BILLS, _args())
    assert card.status == "card", card.text
    shown = card.card
    assert figures(shown)["Total"] == ["1080.75"]
    assert figures(shown)["Row 2"] == ["860.00"]
    assert figures(shown)["Row 3"] == ["220.75"]
    assert books_amounts(shown) == ["860.00", "860.00", "220.75", "220.75"]
    assert filled_pairs(shown) == [("date_format", "%Y-%m-%d")]
    lines = dict(shown["lines"])
    assert "Initech Supply, B-771 of 15 Dec 2025, due 14 Jan 2026" in lines["Row 2"]
    assert "Pied Piper Parts, B-772 of 22 Dec 2025, due 21 Jan 2026" in lines["Row 3"]
    with engine.connect() as conn:
        start = books_start(company_ctx(conn))
    assert lines["Posts"] == (f"Each bill posts on {start.day} {start:%b %Y}, when these books "
                              "start, against 1910 Temporary Opening, and keeps its own date, due "
                              "date and old number.")
    out = approve(engine, card)
    assert out.status == "committed", out.text
    assert out.data["batch"] == 1
    assert out.data["count"] == 2
    assert out.data["total"] == "1080.75"
    numbers = out.data["numbers"]
    assert len(numbers) == 2
    assert out.text == (f"Imported 2 open bills from bills.csv as batch 1: {numbers[0]} to "
                        f"{numbers[1]}, 1080.75 USD.")
    assert all(number.startswith("BILL-") for number in numbers)
    tails = [int(number.rsplit("-", 1)[1]) for number in numbers]
    assert tails == [tails[0], tails[0] + 1]
    assert ledger_lines(engine)[-4:] == [
        {"account": "1910", "name": "Temporary Opening", "side": "debit", "amount": "860.00"},
        {"account": "2100", "name": "Accounts Payable", "side": "credit",
         "amount": "860.00", "party": "Initech Supply"},
        {"account": "1910", "name": "Temporary Opening", "side": "debit", "amount": "220.75"},
        {"account": "2100", "name": "Accounts Payable", "side": "credit",
         "amount": "220.75", "party": "Pied Piper Parts"},
    ]
    found = batches(engine)
    assert len(found) == 1
    batch = found[0]
    assert (batch["number"], batch["kind"], batch["file_name"], batch["row_count"],
            batch["total"]) == (1, "open_bills", "bills.csv", 2, "1080.75")
    oldest = oldest_batch(engine, "open_bills")
    assert oldest is not None and oldest["number"] == 1
    assert oldest["file_name"] == "bills.csv" and oldest["total"] == "1080.75"
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        made = list(conn.execute(select(purchase_tables.purchase_bill).where(
            purchase_tables.purchase_bill.c.company_id == ctx.company_id,
            purchase_tables.purchase_bill.c.number.in_(numbers)).order_by(
                purchase_tables.purchase_bill.c.number)).mappings())
    assert [(row["old_number"], row["original_date"], row["bill_date"], row["made_by"],
             row["opening"]) for row in made] == [
        ("B-771", date(2025, 12, 15), start, "move_in", True),
        ("B-772", date(2025, 12, 22), start, "move_in", True)]
    assert [row["due_date"] for row in made] == [date(2026, 1, 14), date(2026, 1, 21)]


def test_same_old_number_for_two_suppliers_passes(engine):
    prepare(engine)
    hold_csv(engine, "owner", "shared.csv",
             ("supplier,old_number,original_date,due_date,open_amount\n"
              "Initech Supply,B-900,2025-12-15,2026-01-14,100.00\n"
              "Pied Piper Parts,B-900,2025-12-16,2026-01-15,200.00\n").encode())
    _card, out = run(engine, BILLS, _args(file="shared.csv"))
    assert out.data["count"] == 2
    assert out.data["numbers"][0] != out.data["numbers"][1]

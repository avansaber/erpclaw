"""`run_year_end_checklist` through the door, on fresh made-up books."""
from __future__ import annotations

from datetime import date

from erpclaw_core import door

from year_end_books import (add_draft, books, freeze_account, mismatched_stock, owner, ready_2026,  # noqa: F401
                            stock_through_door, trading_2026, year_row)

NAMES = ["earlier_years", "periods", "next_year", "retained_earnings", "chain", "trial_balance", "drafts",
         "stock", "balances"]


def test_ready_year_passes_every_gate(books, owner):
    ready_2026(books)
    read = door.act(books, "run_year_end_checklist", {"year": 2026}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["year"] == 2026
    assert read["data"]["ready"] is True
    assert [item["name"] for item in read["data"]["items"]] == NAMES
    assert [item["pass"] for item in read["data"]["items"]] == [True] * 9
    assert read["data"]["items"][1] == {"name": "periods", "pass": True, "figure": "12 of 12"}
    assert read["data"]["items"][3]["figure"] == "3100"
    assert read["data"]["items"][7] == {"name": "stock", "pass": True, "figure": "no stock items"}
    assert read["data"]["items"][8]["figure"] == "profit 20,000.00 to 3100"
    text = read["text"]
    assert text.startswith("Year-end checklist for 2026. Earlier years closed: pass. "
                           "Periods locked: pass (12 of 12). Next year exists: pass. "
                           "Retained earnings: pass (3100). Chain verifies: pass. "
                           "Trial balance: pass (0.00). Drafts: pass. Stock: pass (no stock items)."), text
    assert "4100 Sales: credit 50,000.00." in text
    assert "6100 Rent: debit 30,000.00." in text
    assert "Net profit 20,000.00 to 3100 Retained Earnings." in text
    assert text.endswith("Ready to close."), text
    assert read["amounts"] == [
        {"what": "row", "of": "4100", "value": "50000.00", "currency": "USD"},
        {"what": "row", "of": "6100", "value": "30000.00", "currency": "USD"},
        {"what": "value", "of": "net", "value": "20000.00", "currency": "USD"}]


def test_one_draft_fails_only_the_drafts_gate(books, owner):
    ready_2026(books)
    add_draft(books)
    read = door.act(books, "run_year_end_checklist", {"year": 2026}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["ready"] is False
    assert [item["pass"] for item in read["data"]["items"]] == [True] * 6 + [False] + [True] * 2
    assert read["data"]["items"][6] == {
        "name": "drafts", "pass": False, "figure": "1 draft document dated in 2026: INV-2026-0041, 90.00"}
    assert "Drafts: fail (1 draft document dated in 2026: INV-2026-0041, 90.00)." in read["text"]
    assert read["text"].endswith("Not ready: fix 1 item(s), then close."), read["text"]


def test_drafts_outside_the_year_do_not_count(books, owner):
    ready_2026(books)
    add_draft(books, number="INV-2027-0001", total="10.00", posting_date=date(2027, 1, 5))
    read = door.act(books, "run_year_end_checklist", {"year": 2026}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["ready"] is True, read["text"]


def test_stock_mismatch_fails_with_both_figures(books, owner):
    trading_2026(books)
    mismatched_stock(books, owner)
    from year_end_books import close_direct, lock
    lock(books, date(2025, 12, 31))
    close_direct(books, 2025)
    lock(books, date(2026, 12, 31))
    read = door.act(books, "run_year_end_checklist", {"year": 2026}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["ready"] is False
    assert read["data"]["items"][7] == {"name": "stock", "pass": False, "figure": "1,195.00 vs 1,200.00"}
    assert "Stock: fail (1,195.00 vs 1,200.00)." in read["text"]
    assert read["text"].endswith("Not ready: fix 1 item(s), then close."), read["text"]


def test_matching_stock_passes(books, owner):
    trading_2026(books)
    stock_through_door(books, owner, "10", "119.50")
    from year_end_books import close_direct, lock
    lock(books, date(2025, 12, 31))
    close_direct(books, 2025)
    lock(books, date(2026, 12, 31))
    read = door.act(books, "run_year_end_checklist", {"year": 2026}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["ready"] is True, read["text"]
    assert read["data"]["items"][7] == {"name": "stock", "pass": True, "figure": "1,195.00 = 1,195.00"}


def test_stock_off_with_stock_items_cannot_check(books, owner):
    from erpclaw_core.plugins import disable_plugin

    trading_2026(books)
    stock_through_door(books, owner, "10", "119.50")
    from year_end_books import close_direct, lock
    lock(books, date(2025, 12, 31))
    close_direct(books, 2025)
    lock(books, date(2026, 12, 31))
    with books.begin() as conn:
        disable_plugin(conn, "warehouse")  # both depend on stock, so they go off first
        disable_plugin(conn, "manufacturing")
        disable_plugin(conn, "stock")
    read = door.act(books, "run_year_end_checklist", {"year": 2026}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["ready"] is False
    assert read["data"]["items"][7] == {"name": "stock", "pass": False, "figure": "cannot check: stock is off"}
    assert "Stock: fail (cannot check: stock is off)." in read["text"]


def test_frozen_balance_fails_the_balances_gate_with_the_account_named(books, owner):
    ready_2026(books)
    freeze_account(books, "6100")
    read = door.act(books, "run_year_end_checklist", {"year": 2026}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["ready"] is False
    assert read["data"]["items"][8] == {
        "name": "balances", "pass": False, "figure": "6100 Rent frozen with balance 30,000.00"}
    assert "6100 Rent is frozen and has a balance; the year cannot close past it." in read["text"]
    assert "Net profit" not in read["text"]


def test_closed_year_is_never_ready(books, owner):
    ready_2026(books)
    card = door.act(books, "close_year", {"year": 2026}, owner)
    assert card["kind"] == "card", card
    assert door.approve(books, card["card_id"], card["digest"], owner)["kind"] == "posted"
    assert year_row(books, 2026)["status"] == "closed"
    read = door.act(books, "run_year_end_checklist", {"year": 2026}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["ready"] is False
    assert read["data"]["items"][1] == {"name": "periods", "pass": False, "figure": "0 of 12"}


def test_unknown_year_is_refused(books, owner):
    refused = door.act(books, "run_year_end_checklist", {"year": 2030}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "no_year"
    assert refused["text"] == "That fiscal year is not in this company's books."

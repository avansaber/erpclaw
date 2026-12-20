"""`close_year` through the door: the card, the posting, the refusals, the rights."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import administration, door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY

from year_end_books import (COMPANY, add_draft, books, close_direct, ctx_of, delete_year, freeze_account,  # noqa: F401
                            lock, mismatched_stock, owner, period_statuses, post, ready_2026, stock_through_door,
                            trading_2026, year_row)


def test_close_posts_the_closing_lines_and_locks_the_year_for_good(books, owner):
    ready_2026(books)
    card = door.act(books, "close_year", {"year": 2026}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Close the year"
    assert [(row["label"], row["value"]) for row in card["rows"]] == [
        ("Company", COMPANY), ("Year", "2026"), ("Periods", "12 of 12 locked"),
        ("4100 Sales", "Credit 50,000.00"), ("6100 Rent", "Debit 30,000.00"),
        ("Net", "Profit 20,000.00 to 3100 Retained Earnings"), ("Stock", "no stock items")]
    assert [row["amounts"] for row in card["rows"]] == [[], [], [], ["50000.00"], ["30000.00"], ["20000.00"], []]
    assert [(book["text"], book["amount"]) for book in card["books"]] == [
        ("4100 Sales: debit 50,000.00", "50000.00"), ("6100 Rent: credit 30,000.00", "30000.00"),
        ("3100 Retained Earnings: credit 20,000.00", "20000.00")]
    assert card["warnings"] == ["Closed years never reopen."]
    assert "business_date" not in card

    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "Closed fiscal year 2026. Profit 20,000.00 USD carried to 3100 Retained Earnings."
    assert posted["data"] == {"year": 2026, "net": "20000.00"}
    assert posted["amounts"] == [{"what": "value", "of": "2026", "value": "20000.00", "currency": "USD"}]
    assert len(posted["ledger"]) == 1
    entry = posted["ledger"][0]
    assert (entry["date"], entry["voucher_type"]) == ("2026-12-31", "year_end_close")
    assert [(line["account"], line["side"], line["amount"], line["party"]) for line in entry["lines"]] == [
        ("4100", "debit", "50000.00", None), ("6100", "credit", "30000.00", None),
        ("3100", "credit", "20000.00", None)]

    assert year_row(books, 2026)["status"] == "closed"
    assert period_statuses(books, 2026) == ["closed"] * 12
    with books.connect() as conn:
        fy2026 = conn.execute(select(m.fiscal_year.c.id).where(
            m.fiscal_year.c.label == 2026)).scalar_one()
        close = conn.execute(select(m.fiscal_year_close).where(
            m.fiscal_year_close.c.fiscal_year_id == fy2026)).mappings().one()
        assert close["closing_posting_id"] == conn.execute(select(m.posting.c.id).where(
            m.posting.c.seq == entry["seq"])).scalar_one()
        assert close["closed_by"] == "owner" and close["closed_at"] is not None
        key = conn.execute(select(m.approval.c.operation_key).where(
            m.approval.c.id == card["card_id"])).scalar_one()
        found = REGISTRY.contracts["close_year"].find_by_operation_key(company_ctx(conn), key)
        assert found is not None and found.data == posted["data"] and found.text == posted["text"]
        assert REGISTRY.contracts["close_year"].find_by_operation_key(company_ctx(conn), "unknown") is None

    again = door.act(books, "close_year", {"year": 2026}, owner)
    assert (again["kind"], again["code"]) == ("refusal", "year_closed"), again
    assert again["text"] == "Fiscal year 2026 is already closed."
    with books.begin() as conn:
        ctx = ctx_of(conn)
        acc = {n: ledger.account_by_number(ctx, n)["id"] for n in ("1100", "4100")}
        with pytest.raises(Refusal) as caught:
            ledger.post(ctx, date(2026, 7, 1), "journal", "late",
                        [ledger.Line(acc["1100"], debit=Decimal("1.00")),
                         ledger.Line(acc["4100"], credit=Decimal("1.00"))])
        assert caught.value.code == "period_closed"


def test_drafts_do_not_block_the_close(books, owner):
    ready_2026(books)
    add_draft(books)
    assert door.act(books, "run_year_end_checklist", {"year": 2026}, owner)["data"]["ready"] is False
    card = door.act(books, "close_year", {"year": 2026}, owner)
    assert card["kind"] == "card", card
    assert door.approve(books, card["card_id"], card["digest"], owner)["kind"] == "posted"


def test_loss_year_debits_retained_earnings(books, owner):
    post(books, date(2026, 3, 10), "1100", "4100", "10000.00")
    post(books, date(2026, 6, 5), "6100", "1100", "30000.00")
    lock(books, date(2025, 12, 31))
    close_direct(books, 2025)
    lock(books, date(2026, 12, 31))
    card = door.act(books, "close_year", {"year": 2026}, owner)
    assert card["kind"] == "card", card
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Net"] == "Loss 20,000.00 to 3100 Retained Earnings"
    assert card["books"][-1] == {"text": "3100 Retained Earnings: debit 20,000.00", "amount": "20000.00"}
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "Closed fiscal year 2026. Loss 20,000.00 USD carried to 3100 Retained Earnings."
    assert posted["data"] == {"year": 2026, "net": "-20000.00"}
    assert [(line["account"], line["side"], line["amount"]) for line in posted["ledger"][0]["lines"]] == [
        ("4100", "debit", "10000.00"), ("6100", "credit", "30000.00"), ("3100", "debit", "20000.00")]


def test_quiet_year_closes_without_a_posting(books, owner):
    lock(books, date(2025, 12, 31))
    close_direct(books, 2025)
    lock(books, date(2026, 12, 31))
    card = door.act(books, "close_year", {"year": 2026}, owner)
    assert card["kind"] == "card", card
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Net"] == "No profit or loss; nothing is carried to 3100 Retained Earnings."
    assert card["books"] == [{"text": "Nothing is posted: every income and expense balance is zero.", "amount": None}]
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"year": 2026, "net": "0.00"} and posted["amounts"] == []
    assert posted["ledger"] == []
    assert year_row(books, 2026)["status"] == "closed"


def test_close_refuses_in_engine_order(books, owner):
    refused = door.act(books, "close_year", {"year": 2030}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "no_year"), refused
    assert refused["text"] == "That fiscal year is not in this company's books."

    refused = door.act(books, "close_year", {"year": 2026}, owner)
    assert refused["code"] == "earlier_year_open", refused
    assert refused["text"] == "An earlier fiscal year is still open; years close in order."

    lock(books, date(2025, 12, 31))
    close_direct(books, 2025)
    refused = door.act(books, "close_year", {"year": 2026}, owner)
    assert refused["code"] == "periods_not_locked", refused
    assert refused["text"] == "Lock every period of the year first: the period starting 01 Jan 2026 is open."

    lock(books, date(2026, 12, 31))
    freeze_account(books, "3100")
    refused = door.act(books, "close_year", {"year": 2026}, owner)
    assert refused["code"] == "retained_earnings", refused
    assert refused["text"] == "The retained earnings account must be an equity account, not a group and not frozen."


def test_close_posts_its_line_on_a_frozen_balance(books, owner):
    ready_2026(books)
    freeze_account(books, "6100")
    card = door.act(books, "close_year", {"year": 2026}, owner)
    assert card["kind"] == "card", card
    assert ("6100 Rent: credit 30,000.00", "30000.00") in [(book["text"], book["amount"]) for book in card["books"]]
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert ("6100", "credit", "30000.00", None) in [
        (line["account"], line["side"], line["amount"], line["party"]) for line in posted["ledger"][0]["lines"]]


def test_close_refuses_stock_mismatch(books, owner):
    trading_2026(books)
    mismatched_stock(books, owner)
    lock(books, date(2025, 12, 31))
    close_direct(books, 2025)
    lock(books, date(2026, 12, 31))
    refused = door.act(books, "close_year", {"year": 2026}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "stock_mismatch"), refused
    assert refused["text"] == ("Stock on hand is worth 1,195.00 but 1300 Inventory says 1,200.00; "
                               "resolve the difference, then close.")


def test_close_with_matching_stock_shows_the_match(books, owner):
    trading_2026(books)
    stock_through_door(books, owner, "10", "119.50")
    lock(books, date(2025, 12, 31))
    close_direct(books, 2025)
    lock(books, date(2026, 12, 31))
    card = door.act(books, "close_year", {"year": 2026}, owner)
    assert card["kind"] == "card", card
    rows = {row["label"]: row for row in card["rows"]}
    assert rows["Stock"]["value"] == "matches (1,195.00 = 1,195.00)"
    assert rows["Stock"]["amounts"] == ["1195.00", "1195.00"]
    assert door.approve(books, card["card_id"], card["digest"], owner)["kind"] == "posted"


def test_close_refuses_without_a_next_year(books, owner):
    delete_year(books, 2027)
    lock(books, date(2025, 12, 31))
    close_direct(books, 2025)
    lock(books, date(2026, 12, 31))
    refused = door.act(books, "close_year", {"year": 2026}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "no_next_year"), refused
    assert refused["text"] == "Create the next fiscal year first; it is where the year carries forward."


def test_close_refuses_a_broken_chain(books, owner):
    ready_2026(books)
    with books.begin() as conn:
        ctx = ctx_of(conn)
        conn.execute(m.posting_chain_head.update().where(
            m.posting_chain_head.c.company_id == ctx.company_id).values(last_hash="f" * 64))
    refused = door.act(books, "close_year", {"year": 2026}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "chain_broken"), refused
    assert refused["text"] == "The books' chain does not verify; a year is not closed on books that fail it."


@pytest.mark.postgres_only("roles and grants")
def test_approve_needs_close_period(books, owner):
    ready_2026(books)
    with books.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, "clerk", ["view", "draft", "approve", "post"], [cid])
    clerk = door.person(books, "clerk")
    card = door.act(books, "close_year", {"year": 2026}, owner)
    assert card["kind"] == "card", card
    assert card["approvable"] is True
    assert door.waiting(books, clerk) == []
    refused = door.approve(books, card["card_id"], card["digest"], clerk)
    assert (refused["kind"], refused["code"]) == ("refusal", "forbidden"), refused
    assert year_row(books, 2026)["status"] == "open"
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted

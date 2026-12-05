"""The import card puts fed lines into the bank account's open file statement: a CSV statement in
draft, then the feed's lines with a repeat skipped and later imported, end as one draft statement."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from erpclaw_core import door

import feeds_import_support as helper

FILE = "date,amount,description,reference\n2026-11-05,270.00,Bright Dental payment,PAY-7\n"


@pytest.fixture
def books(monkeypatch, tmp_path):
    yield from helper.open_books(monkeypatch, tmp_path)


def _card(engine, skip=None):
    fields = {"bank_account": "1100"}
    if skip is not None:
        fields["skip"] = skip
    card = helper.propose(engine, "import_feed_lines", fields)
    assert card.status == "card", (card.status, card.text)
    return card


def test_a_file_statement_then_fed_lines_make_one_draft_statement(books):
    helper.approve(books, helper.propose(books, "import_statement", {
        "account": "1100", "file_name": "november.csv", "content": FILE}))
    helper.fetch(books, [helper.account("sf1", "Checking", [
        helper.line("TXN-1", "2026-11-05", "270.00", "Bright Dental payment"),
        helper.line("TXN-2", "2026-11-06", "-12.00", "Monthly fee")])], n=1)
    helper.bind(books, "Checking")
    card = _card(books, skip=[{"date": "2026-11-05", "amount": "270.00",
                               "description": "Bright Dental payment"}])
    assert helper.card_lines(card.card)["Statement"] == "november.csv (open)"
    assert helper.approve(books, card).data == {"statement": "november.csv", "added": 1, "skipped": 1}
    helper.fetch(books, [helper.account("sf1", "Checking", [
        helper.line("TXN-1", "2026-11-05", "270.00", "Bright Dental payment"),
        helper.line("TXN-2", "2026-11-06", "-12.00", "Monthly fee"),
        helper.line("TXN-7", "2026-11-05", "270.00", "Bright Dental payment")])], n=2)
    card = _card(books)
    assert helper.card_lines(card.card)["Statement"] == "november.csv (open)"
    assert card.card["warnings"] == [
        "2026-11-05 270.00 Bright Dental payment may repeat a booked line and will import (november.csv line 1)."]
    assert helper.approve(books, card).data == {"statement": "november.csv", "added": 1, "skipped": 0}
    staged = helper.staged_rows(books)
    assert {key: (row["state"], row["statement_name"]) for key, row in staged.items()} == {
        ("sf1", "TXN-1"): ("skipped", None), ("sf1", "TXN-2"): ("imported", "november.csv"),
        ("sf1", "TXN-7"): ("imported", "november.csv")}
    answer = door.act(books, "list_statements", {"account": "1100"}, door.person(books))
    assert answer["kind"] == "read", answer
    assert answer["data"]["statements"] == [
        {"name": "november.csv", "account": "1100 Bank", "format": "csv", "statement_date": "2026-11-06",
         "lines": 3, "total": "528.00", "status": "draft"}]
    found = helper.statements(books)
    assert list(found) == ["november.csv"]
    assert (found["november.csv"]["line_count"], found["november.csv"]["total_amount"],
            found["november.csv"]["statement_date"]) == (3, Decimal("528.00"), date(2026, 11, 6))


def test_with_no_draft_statement_the_card_names_a_new_feed_statement(books):
    helper.approve(books, helper.propose(books, "import_statement", {
        "account": "1100", "file_name": "november.csv", "content": FILE}))
    helper.approve(books, helper.propose(books, "reconcile_account", {
        "account": "1100", "statement": "november.csv", "statement_date": helper.TODAY,
        "closing_balance": "0.00"}))
    helper.fetch(books, [helper.account("sf1", "Checking", [
        helper.line("TXN-2", "2026-11-06", "-12.00", "Monthly fee")])], n=1)
    helper.bind(books, "Checking")
    card = _card(books)
    assert helper.card_lines(card.card)["Statement"] == "feed-1100-1 (new)"
    assert helper.approve(books, card).data == {"statement": "feed-1100-1", "added": 1, "skipped": 0}
    found = helper.statements(books)
    assert (found["november.csv"]["status"], found["november.csv"]["line_count"]) == ("reconciled", 1)
    assert (found["feed-1100-1"]["status"], found["feed-1100-1"]["line_count"]) == ("draft", 1)

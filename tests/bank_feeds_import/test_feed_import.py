"""Importing staged feed lines into draft statements: the open draft statement or a new one, the reconciliation in
between, a late line, a repeat skipped by its facts and a repeat imported with a warning, a line already in the
books, refusals, and one card approved twice."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from erpclaw_core import door
from erpclaw_core.common import Refusal

import feeds_import_support as helper

FILE = "date,amount,description,reference\n2026-11-05,270.00,Bright Dental payment,PAY-7\n"


@pytest.fixture
def books(monkeypatch, tmp_path):
    yield from helper.open_books(monkeypatch, tmp_path)


def _import_card(engine, skip=None):
    fields = {"bank_account": "1100"}
    if skip is not None:
        fields["skip"] = skip
    card = helper.propose(engine, "import_feed_lines", fields)
    assert card.status == "card", (card.status, card.text)
    return card


def _reconcile(engine, statement):
    return helper.approve(engine, helper.propose(engine, "reconcile_account", {
        "account": "1100", "statement": statement, "statement_date": helper.TODAY, "closing_balance": "0.00"}))


def _statement_list(engine) -> list:
    answer = door.act(engine, "list_statements", {"account": "1100"}, door.person(engine))
    assert answer["kind"] == "read", answer
    return [(s["name"], s["format"], s["statement_date"], s["lines"], s["total"], s["status"])
            for s in answer["data"]["statements"]]


def test_fetch_bind_import_reconcile_and_import_again(books):
    data = helper.fetch(books, [helper.account("sf1", "Checking", [
        helper.line("TXN-1", "2026-11-05", "1200.00", "Opening transfer"),
        helper.line("TXN-2", "2026-11-06", "-45.50", "Office supplies"),
        helper.line("TXN-3", "2026-11-07", "-12.00", "Monthly fee")])], n=1)
    assert (data["staged"], data["total"]) == (3, "1142.50")
    helper.bind(books, "Checking")
    card = _import_card(books)
    lines = helper.card_lines(card.card)
    assert lines["Statement"] == "feed-1100-1 (new)"
    assert lines["Total"] == "1,142.50 USD"
    assert helper.card_figures(card.card) == {
        "2026-11-05 1200.00 Opening transfer": ["1200.00"],
        "2026-11-06 -45.50 Office supplies": ["-45.50"],
        "2026-11-07 -12.00 Monthly fee": ["-12.00"],
        "Total": ["1142.50"]}
    assert card.card["books"] == ["Nothing is posted; the lines go into the statement as draft lines."]
    assert card.card["warnings"] == []
    assert helper.approve(books, card).data == {"statement": "feed-1100-1", "added": 3, "skipped": 0}
    staged = helper.staged_rows(books)
    assert {(r["state"], r["statement_name"]) for r in staged.values()} == {("imported", "feed-1100-1")}
    _reconcile(books, "feed-1100-1")
    data = helper.fetch(books, [helper.account("sf1", "Checking", [
        helper.line("TXN-3", "2026-11-07", "-12.00", "Monthly fee"),
        helper.line("TXN-4", "2026-11-10", "-20.00", "ATM fee")])], n=2)
    assert (data["staged"], data["total"]) == (1, "-20.00")
    card = _import_card(books)
    assert helper.card_lines(card.card)["Statement"] == "feed-1100-2 (new)"
    assert helper.card_figures(card.card) == {"2026-11-10 -20.00 ATM fee": ["-20.00"], "Total": ["-20.00"]}
    assert helper.approve(books, card).data == {"statement": "feed-1100-2", "added": 1, "skipped": 0}
    assert _statement_list(books) == [
        ("feed-1100-2", "feed", "2026-11-10", 1, "-20.00", "draft"),
        ("feed-1100-1", "feed", "2026-11-07", 3, "1142.50", "reconciled")]


def test_a_late_line_goes_into_a_new_statement_and_the_reconciled_one_stays(books):
    helper.fetch(books, [helper.account("sf1", "Checking", [
        helper.line("TXN-1", "2026-11-12", "-9.99", "Late fee")])], n=1)
    helper.bind(books, "Checking")
    helper.approve(books, _import_card(books))
    _reconcile(books, "feed-1100-1")
    data = helper.fetch(books, [helper.account("sf1", "Checking", [
        helper.line("TXN-1", "2026-11-12", "-9.99", "Late fee"),
        helper.line("TXN-0", "2026-11-11", "-5.00", "Late posting fee")])], n=2)
    assert (data["staged"], data["total"]) == (1, "-5.00")
    card = _import_card(books)
    assert helper.card_figures(card.card) == {"2026-11-11 -5.00 Late posting fee": ["-5.00"], "Total": ["-5.00"]}
    assert helper.approve(books, card).data == {"statement": "feed-1100-2", "added": 1, "skipped": 0}
    found = helper.statements(books)
    assert (found["feed-1100-1"]["status"], found["feed-1100-1"]["line_count"],
            found["feed-1100-1"]["total_amount"]) == ("reconciled", 1, Decimal("-9.99"))
    assert (found["feed-1100-2"]["status"], found["feed-1100-2"]["statement_date"],
            found["feed-1100-2"]["total_amount"]) == ("draft", date(2026, 11, 11), Decimal("-5.00"))


def test_a_repeat_of_a_file_line_is_skipped_by_its_facts_then_a_second_repeat_imports_with_a_warning(books):
    helper.approve(books, helper.propose(books, "import_statement", {
        "account": "1100", "file_name": "november.csv", "content": FILE}))
    data = helper.fetch(books, [helper.account("sf1", "Checking", [
        helper.line("TXN-1", "2026-11-05", "270.00", "Bright Dental payment"),
        helper.line("TXN-2", "2026-11-06", "-12.00", "Monthly fee")])], n=1)
    assert (data["staged"], data["total"]) == (2, "258.00")
    helper.bind(books, "Checking")
    card = _import_card(books, skip=[{"date": "2026-11-05", "amount": "270.00",
                                      "description": "bright  dental PAYMENT"}])
    assert helper.card_figures(card.card) == {"2026-11-06 -12.00 Monthly fee": ["-12.00"], "Total": ["-12.00"],
                                              "Possible repeat": ["270.00"], "Skipped": ["270.00"]}
    repeat = helper.card_lines(card.card)["Possible repeat"]
    assert repeat.startswith("2026-11-05 270.00 Bright Dental payment may repeat november.csv line 1: skipped.")
    assert card.card["warnings"] == []
    assert helper.approve(books, card).data == {"statement": "november.csv", "added": 1, "skipped": 1}
    staged = helper.staged_rows(books)
    assert (staged[("sf1", "TXN-1")]["state"], staged[("sf1", "TXN-1")]["statement_name"]) == ("skipped", None)
    assert (staged[("sf1", "TXN-2")]["state"], staged[("sf1", "TXN-2")]["statement_name"]) == (
        "imported", "november.csv")
    # The skipped id is not staged again; another id with the same facts is.
    data = helper.fetch(books, [helper.account("sf1", "Checking", [
        helper.line("TXN-1", "2026-11-05", "270.00", "Bright Dental payment"),
        helper.line("TXN-2", "2026-11-06", "-12.00", "Monthly fee"),
        helper.line("TXN-7", "2026-11-05", "270.00", "Bright Dental payment")])], n=2)
    assert (data["staged"], data["total"]) == (1, "270.00")
    card = _import_card(books)
    assert helper.card_figures(card.card) == {"2026-11-05 270.00 Bright Dental payment": ["270.00"],
                                              "Total": ["270.00"], "Possible repeat": ["270.00"]}
    assert helper.card_lines(card.card)["Possible repeat"].startswith(
        "2026-11-05 270.00 Bright Dental payment may repeat november.csv line 1: it will be imported.")
    assert card.card["warnings"] == [
        "2026-11-05 270.00 Bright Dental payment may repeat a booked line and will import (november.csv line 1)."]
    assert helper.approve(books, card).data == {"statement": "november.csv", "added": 1, "skipped": 0}
    assert helper.staged_rows(books)[("sf1", "TXN-7")]["state"] == "imported"


def test_two_lines_of_one_fetch_with_the_same_facts_name_each_other(books):
    helper.fetch(books, [helper.account("sf1", "Checking", [
        helper.line("TXN-1", "2026-11-05", "8.00", "Coffee"),
        helper.line("TXN-2", "2026-11-05", "8.00", "Coffee")])], n=1)
    helper.bind(books, "Checking")
    card = _import_card(books)
    assert helper.card_figures(card.card)["Total"] == ["16.00"]
    assert card.card["warnings"] == [
        "2026-11-05 8.00 Coffee may repeat 2026-11-05 8.00 Coffee, another line of this import, and will import."]


def test_a_skip_entry_that_takes_no_line_is_refused(books):
    helper.fetch(books, [helper.account("sf1", "Checking", [
        helper.line("TXN-1", "2026-11-05", "10.00", "Shop")])], n=1)
    helper.bind(books, "Checking")
    with pytest.raises(Refusal) as caught:
        helper.propose(books, "import_feed_lines", {"bank_account": "1100", "skip": [
            {"date": "2026-11-06", "amount": "10.00", "description": "Shop"}]})
    assert caught.value.code == "skip_unknown"
    assert "2026-11-06 10.00 Shop" in str(caught.value)


def test_nothing_staged_is_refused(books):
    helper.fetch(books, [helper.account("sf1", "Checking", [])], n=1)
    helper.bind(books, "Checking")
    with pytest.raises(Refusal) as caught:
        helper.propose(books, "import_feed_lines", {"bank_account": "1100"})
    assert caught.value.code == "nothing_to_import"


def test_a_line_whose_id_is_in_the_books_is_shown_and_left_out(books):
    """A second provider account bound to the same bank account through the table helper, a state the bind card
    refuses, so the bank's own id check is what keeps the line out."""
    import erpclaw_bank_feeds.tables as t

    helper.fetch(books, [helper.account("sf1", "Checking", [
        helper.line("SAME", "2026-11-05", "30.00", "Shop")])], n=1)
    helper.bind(books, "Checking")
    helper.approve(books, _import_card(books))
    helper.fetch(books, [
        helper.account("sf1", "Checking", []),
        helper.account("sf2", "Savings", [helper.line("SAME", "2026-11-05", "30.00", "Shop"),
                                          helper.line("NEW", "2026-11-06", "40.00", "Other")])], n=2)
    rows = helper.map_rows(books)
    with books.begin() as conn:
        t.set_account_bank(conn, rows["sf2"]["company_id"], rows["sf2"]["id"], helper.account_id(books, "1100"))
    card = _import_card(books)
    figures = helper.card_figures(card.card)
    assert (figures["Total"], figures["Already in the books"]) == (["40.00"], ["30.00"])
    assert "2026-11-05 30.00 Shop" not in figures
    assert helper.approve(books, card).data == {"statement": "feed-1100-1", "added": 1, "skipped": 0}
    staged = helper.staged_rows(books)
    assert staged[("sf2", "SAME")]["state"] == "skipped"
    assert (staged[("sf2", "NEW")]["state"], staged[("sf2", "NEW")]["statement_name"]) == ("imported", "feed-1100-1")


def test_one_card_approved_twice_imports_once(books):
    helper.fetch(books, [helper.account("sf1", "Checking", [
        helper.line("TXN-1", "2026-11-05", "10.00", "Shop")])], n=1)
    helper.bind(books, "Checking")
    card = _import_card(books)
    first = helper.approve(books, card)
    again = helper.approve(books, card)
    assert first.data == again.data == {"statement": "feed-1100-1", "added": 1, "skipped": 0}
    assert list(helper.statements(books)) == ["feed-1100-1"]
    assert helper.statements(books)["feed-1100-1"]["line_count"] == 1


def test_more_than_twenty_lines_show_twenty_rows_and_a_count(books):
    helper.fetch(books, [helper.account("sf1", "Checking", [
        helper.line(f"TXN-{pos:02d}", "2026-11-05", "1.00", f"Line {pos:02d}") for pos in range(22)])], n=1)
    helper.bind(books, "Checking")
    card = _import_card(books)
    assert helper.card_lines(card.card)["More"] == "…and 2 more"
    figures = helper.card_figures(card.card)
    assert figures["Total"] == ["22.00"]
    assert len([label for label in figures if label.startswith("2026-11-05")]) == 20
    assert helper.approve(books, card).data == {"statement": "feed-1100-1", "added": 22, "skipped": 0}


def test_a_line_the_bank_leaves_out_after_the_card_was_made_refuses_as_stale(books, monkeypatch):
    """The bank's id check at approval stands in for a line stored by another import in the moment between the
    card's check and its effect: the approval is refused as stale and nothing is saved."""
    import erpclaw_bank_feeds.import_lines as import_lines

    real = import_lines.call_service

    def bank_leaves_one_out(ctx, caller, service, payload):
        answer = real(ctx, caller, service, payload)
        if service == "bank.take_fed_lines":
            return {**answer, "added": int(answer["added"]) - 1, "skipped": 1}
        return answer

    helper.fetch(books, [helper.account("sf1", "Checking", [
        helper.line("TXN-1", "2026-11-05", "10.00", "Shop"),
        helper.line("TXN-2", "2026-11-06", "20.00", "Other")])], n=1)
    helper.bind(books, "Checking")
    card = _import_card(books)
    monkeypatch.setattr(import_lines, "call_service", bank_leaves_one_out)
    out = helper.approvals.approve(books, card.approval_id, card.digest)
    assert (out.status, out.data.get("code")) == ("refused", "stale")
    assert helper.statements(books) == {}
    assert {key: row["state"] for key, row in helper.staged_rows(books).items()} == {
        ("sf1", "TXN-1"): "staged", ("sf1", "TXN-2"): "staged"}

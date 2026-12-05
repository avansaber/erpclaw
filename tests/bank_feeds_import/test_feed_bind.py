"""Binding a provider account by the name the provider gives it: one match, two matches asked, refusals."""
from __future__ import annotations

import pytest

from erpclaw_core.common import Refusal

import feeds_import_support as helper


@pytest.fixture
def books(monkeypatch, tmp_path):
    yield from helper.open_books(monkeypatch, tmp_path)


def _bind_card(engine, provider_account, bank_account="1100"):
    return helper.propose(engine, "bind_feed_account", {
        "connection": helper.LABEL, "provider_account": provider_account, "bank_account": bank_account})


def test_bind_by_name_shows_the_staged_count_and_sets_the_bank_account(books):
    data = helper.fetch(books, [helper.account("sf1", "Checking", [
        helper.line("TXN-1", "2026-11-05", "10.00", "Shop"),
        helper.line("TXN-2", "2026-11-06", "-4.00", "Fee")])], n=1)
    assert (data["staged"], data["unbound"]) == (2, ["Checking"])
    card = _bind_card(books, "  checking ")
    assert card.status == "card", (card.status, card.text)
    lines = helper.card_lines(card.card)
    assert lines["Provider account"] == "Checking, USD"
    assert lines["Bank account"] == "1100 Bank"
    assert lines["Staged lines"] == "2"
    assert card.card["books"] == ["Nothing is posted."]
    assert helper.card_figures(card.card) == {}
    assert helper.approve(books, card).data == {}
    assert helper.map_rows(books)["sf1"]["bank_account_id"] == helper.account_id(books, "1100")


def test_two_accounts_of_one_name_are_asked_then_bound_by_number(books):
    helper.fetch(books, [
        helper.account("sf1", "Checking", []),
        helper.account("sf2", "Checking", [helper.line("TXN-9", "2026-11-07", "3.00", "Pay in")])], n=1)
    with pytest.raises(Refusal) as caught:
        _bind_card(books, "Checking")
    err = caught.value
    assert err.code == "provider_account_ambiguous"
    assert err.options == ["Checking #1", "Checking #2"]
    assert [c["label"] for c in err.data["choices"]] == ["Checking #1 (USD, 0 staged)",
                                                        "Checking #2 (USD, 1 staged)"]
    assert [c["ref"] for c in err.data["choices"]] == ["Checking #1", "Checking #2"]
    assert helper.bind(books, "Checking #2").data == {}
    rows = helper.map_rows(books)
    assert rows["sf1"]["bank_account_id"] is None
    assert rows["sf2"]["bank_account_id"] == helper.account_id(books, "1100")


def test_an_unknown_name_lists_the_provider_accounts(books):
    helper.fetch(books, [helper.account("sf1", "Checking", [])], n=1)
    with pytest.raises(Refusal) as caught:
        _bind_card(books, "Savings")
    assert caught.value.code == "provider_account_unknown"
    assert caught.value.options == ["Checking"]
    assert "Checking" in str(caught.value)


def test_a_provider_account_in_another_currency_is_refused(books):
    helper.fetch(books, [helper.account("sf1", "Checking", [], currency="EUR")], n=1)
    with pytest.raises(Refusal) as caught:
        _bind_card(books, "Checking")
    assert caught.value.code == "feed_currency_mismatch"


def test_one_bank_account_serves_one_provider_account(books):
    helper.fetch(books, [helper.account("sf1", "Checking", []), helper.account("sf2", "Savings", [])], n=1)
    helper.bind(books, "Checking")
    with pytest.raises(Refusal) as caught:
        _bind_card(books, "Savings")
    assert caught.value.code == "bank_account_bound"
    assert helper.map_rows(books)["sf2"]["bank_account_id"] is None


def test_a_provider_account_with_imported_lines_keeps_its_bank_account(books):
    second = helper.add_bank_account(books, "Harbor Savings")
    helper.fetch(books, [helper.account("sf1", "Checking", [
        helper.line("TXN-1", "2026-11-05", "10.00", "Shop")])], n=1)
    helper.bind(books, "Checking")
    helper.approve(books, helper.propose(books, "import_feed_lines", {"bank_account": "1100"}))
    with pytest.raises(Refusal) as caught:
        _bind_card(books, "Checking", second)
    assert caught.value.code == "feed_account_bound"
    assert helper.bind(books, "Checking", "1100").data == {}
    assert helper.map_rows(books)["sf1"]["bank_account_id"] == helper.account_id(books, "1100")


def test_a_provider_account_without_imported_lines_may_move(books):
    second = helper.add_bank_account(books, "Harbor Savings")
    helper.fetch(books, [helper.account("sf1", "Checking", [
        helper.line("TXN-1", "2026-11-05", "10.00", "Shop")])], n=1)
    helper.bind(books, "Checking")
    helper.bind(books, "Checking", second)
    assert helper.map_rows(books)["sf1"]["bank_account_id"] == helper.account_id(books, second)

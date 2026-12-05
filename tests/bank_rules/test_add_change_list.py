"""Add, change and list bank rules, through the door on fresh books."""
from __future__ import annotations

import pytest
from conftest import drop_everything, empty_books

from erpclaw_core import db, door, setup


def approve(engine, owner, card):
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    eng = empty_books()
    try:
        setup.create_company(eng, "Test Co")
        db.mark_demo(eng)
        owner = door.person(eng)
        approve(eng, owner, door.act(eng, "add_bank_account", {
            "name": "Savings 4421", "bank": "First Bank", "account_no": "4421"}, owner))
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _rules(engine, owner, fields=None):
    found = door.act(engine, "list_bank_rules", fields or {}, owner)
    assert found["kind"] == "read", found
    return found["data"]["rules"]


def test_add_change_list_matches_worked_example(books):
    engine, owner = books
    first = approve(engine, owner, door.act(engine, "add_bank_rule", {
        "name": "Bank fees", "text": "fee", "direction": "out",
        "entry_kind": "expense", "account": "6300"}, owner))
    assert first["data"] == {"priority": 1}
    second = approve(engine, owner, door.act(engine, "add_bank_rule", {
        "name": "Cash moves", "text_match": "regex", "text": "^ATM",
        "entry_kind": "transfer", "account": "1110"}, owner))
    assert second["data"] == {"priority": 2}
    assert _rules(engine, owner) == [
        {"name": "Bank fees", "priority": 1, "active": True, "text_match": "contains",
         "text": "fee", "min_amount": None, "max_amount": None, "direction": "out",
         "party": None, "entry_kind": "expense", "account": "6300", "memo": ""},
        {"name": "Cash moves", "priority": 2, "active": True, "text_match": "regex",
         "text": "^ATM", "min_amount": None, "max_amount": None, "direction": "any",
         "party": None, "entry_kind": "transfer", "account": "1110", "memo": ""},
    ]
    off = approve(engine, owner, door.act(engine, "change_bank_rule", {
        "rule": "Bank fees", "active": False}, owner))
    assert off["data"] == {"active": False}
    capped = approve(engine, owner, door.act(engine, "change_bank_rule", {
        "rule": "Cash moves", "max_amount": "100.00"}, owner))
    assert capped["data"] == {"active": True}
    assert _rules(engine, owner) == [
        {"name": "Bank fees", "priority": 1, "active": False, "text_match": "contains",
         "text": "fee", "min_amount": None, "max_amount": None, "direction": "out",
         "party": None, "entry_kind": "expense", "account": "6300", "memo": ""},
        {"name": "Cash moves", "priority": 2, "active": True, "text_match": "regex",
         "text": "^ATM", "min_amount": None, "max_amount": "100.00", "direction": "any",
         "party": None, "entry_kind": "transfer", "account": "1110", "memo": ""},
    ]


def test_second_rule_of_one_name_refuses(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "add_bank_rule", {
        "name": "Bank fees", "entry_kind": "expense", "account": "6300"}, owner))
    refused = door.act(engine, "add_bank_rule", {
        "name": "Bank fees", "entry_kind": "expense", "account": "6300"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "bank_rule_exists"), refused
    assert "Bank fees" in refused["text"]


def test_min_above_max_refuses_naming_both(books):
    engine, owner = books
    refused = door.act(engine, "add_bank_rule", {
        "name": "Bad range", "min_amount": "50.00", "max_amount": "10.00",
        "entry_kind": "expense", "account": "6300"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "bad_rule_range"), refused
    assert "50.00" in refused["text"] and "10.00" in refused["text"]


def test_too_long_pattern_refuses_naming_two_hundred(books):
    engine, owner = books
    refused = door.act(engine, "add_bank_rule", {
        "name": "Too long", "text": "x" * 201,
        "entry_kind": "expense", "account": "6300"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "rule_pattern_too_long"), refused
    assert "200" in refused["text"]
    posted = approve(engine, owner, door.act(engine, "add_bank_rule", {
        "name": "At limit", "text": "x" * 200,
        "entry_kind": "expense", "account": "6300"}, owner))
    assert posted["data"] == {"priority": 1}


def test_bad_pattern_refuses(books):
    engine, owner = books
    refused = door.act(engine, "add_bank_rule", {
        "name": "Bad", "text_match": "regex", "text": "(unclosed",
        "entry_kind": "expense", "account": "6300"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "rule_pattern_bad"), refused


def test_unsafe_patterns_refuse(books):
    engine, owner = books
    for index, pattern in enumerate(["(a+)+", "(ab)*", "\\1", ".*.*.*x"]):
        refused = door.act(engine, "add_bank_rule", {
            "name": f"Unsafe {index}", "text_match": "regex", "text": pattern,
            "entry_kind": "expense", "account": "6300"}, owner)
        assert (refused["kind"], refused["code"]) == ("refusal", "rule_pattern_unsafe"), (pattern, refused)


def test_unknown_party_refuses(books):
    engine, owner = books
    refused = door.act(engine, "add_bank_rule", {
        "name": "Paid", "entry_kind": "expense", "account": "6300",
        "party": "Nobody At All"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "party_unknown"), refused


def test_control_account_refuses(books):
    engine, owner = books
    for number in ("1200", "2100"):
        refused = door.act(engine, "add_bank_rule", {
            "name": f"Control {number}", "entry_kind": "expense", "account": number}, owner)
        assert (refused["kind"], refused["code"]) == ("refusal", "control_account"), (number, refused)


def test_bank_account_as_expense_refuses(books):
    engine, owner = books
    refused = door.act(engine, "add_bank_rule", {
        "name": "Bank expense", "entry_kind": "expense", "account": "1100"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "account_is_bank"), refused


def test_non_bank_as_transfer_refuses(books):
    engine, owner = books
    refused = door.act(engine, "add_bank_rule", {
        "name": "Bad transfer", "entry_kind": "transfer", "account": "6300"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "account_not_bank"), refused


def test_payment_needs_party_and_no_account(books):
    engine, owner = books
    refused = door.act(engine, "add_bank_rule", {
        "name": "No party", "entry_kind": "payment", "account": "6300"}, owner)
    assert refused["kind"] == "refusal", refused
    refused = door.act(engine, "add_bank_rule", {
        "name": "No party", "entry_kind": "payment"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "party_unknown"), refused
    approve(engine, owner, door.act(engine, "add_customer", {"name": "Wayne Enterprises"}, owner))
    posted = approve(engine, owner, door.act(engine, "add_bank_rule", {
        "name": "Receipts", "entry_kind": "payment", "party": "Wayne Enterprises"}, owner))
    assert posted["data"] == {"priority": 1}
    assert _rules(engine, owner)[0]["account"] is None


def test_empty_clears_an_optional_condition(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "add_bank_rule", {
        "name": "Capped", "max_amount": "100.00",
        "entry_kind": "expense", "account": "6300"}, owner))
    assert _rules(engine, owner)[0]["max_amount"] == "100.00"
    approve(engine, owner, door.act(engine, "change_bank_rule", {
        "rule": "Capped", "max_amount": ""}, owner))
    assert _rules(engine, owner)[0]["max_amount"] is None


def test_list_filters_by_active(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "add_bank_rule", {
        "name": "One", "entry_kind": "expense", "account": "6300"}, owner))
    approve(engine, owner, door.act(engine, "add_bank_rule", {
        "name": "Two", "entry_kind": "expense", "account": "6300"}, owner))
    approve(engine, owner, door.act(engine, "change_bank_rule", {
        "rule": "One", "active": False}, owner))
    assert [r["name"] for r in _rules(engine, owner, {"active": True})] == ["Two"]
    assert [r["name"] for r in _rules(engine, owner, {"active": False})] == ["One"]


def test_rule_names_meet_without_case_and_space_runs(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "add_bank_rule", {
        "name": "Bank fees", "entry_kind": "expense", "account": "6300"}, owner))
    refused = door.act(engine, "add_bank_rule", {
        "name": "BANK  fees", "entry_kind": "expense", "account": "6300"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "bank_rule_exists"), refused
    off = approve(engine, owner, door.act(engine, "change_bank_rule", {
        "rule": "bank FEES", "active": False}, owner))
    assert off["data"] == {"active": False}
    assert [(r["name"], r["active"]) for r in _rules(engine, owner)] == [("Bank fees", False)]

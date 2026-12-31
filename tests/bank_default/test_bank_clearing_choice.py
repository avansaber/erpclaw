"""When the books ask which account a customer's money went into, the question also names the clearing accounts, after
the bank accounts, by number; a clearing account is never the default, books with one bank account get no question,
and a refund still asks among the bank accounts only.

Through the door on fresh made-up books (the books of test_bank_default): 1100 Bank, and 1175 Card Settlement made a
clearing account under 1000.
"""
from __future__ import annotations

from test_bank_default import _approve, _ledger_lines, fresh  # noqa: F401 (the books fixture)

from erpclaw_core import door

CUSTOMER = "Bright Dental"


def _books(engine, owner) -> None:
    """A customer with an invoice of 90.00 and the clearing account 1175, beside 1100 Bank."""
    _approve(engine, owner, door.act(engine, "add_customer", {"name": CUSTOMER}, owner))
    _approve(engine, owner, door.act(engine, "add_item", {
        "name": "Cleaning", "price": "90.00", "unit": "each", "kind": "service"}, owner))
    _approve(engine, owner, door.act(engine, "create_invoice", {
        "customer": CUSTOMER, "items": [{"item": "Cleaning", "quantity": "1"}]}, owner))
    _approve(engine, owner, door.act(engine, "add_account", {
        "name": "Card Settlement", "parent": "1000", "number": "1175"}, owner))
    _approve(engine, owner, door.act(engine, "change_account", {"account": "1175", "role": "provider_clearing"}, owner))


def _ask(engine, owner, action: str, fields: dict) -> dict:
    refused = door.act(engine, action, fields, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "account_ambiguous", refused
    return refused


def test_one_bank_account_asks_nothing_and_two_ask_with_the_clearing_account_last(fresh):
    engine, owner = fresh
    _books(engine, owner)
    card = door.act(engine, "record_payment", {"customer": CUSTOMER, "amount": "40.00"}, owner)
    assert card["kind"] == "card", card
    assert [e["value"] for e in card["filled_in"] if e["field"] == "account"] == ["1100 Bank"]
    posted = _approve(engine, owner, card)
    assert {ln["account"] for ln in _ledger_lines(posted) if ln["side"] == "debit"} == {"1100"}
    _approve(engine, owner, door.act(engine, "add_bank_account", {"name": "Checking"}, owner))
    refused = _ask(engine, owner, "record_payment", {"customer": CUSTOMER, "amount": "50.00"})
    assert refused["text"] == "Which account did the money go into: 1100 Bank, 1110 Checking, 1175 Card Settlement?"
    assert [c["label"] for c in refused["choices"]] == ["1100 Bank", "1110 Checking", "1175 Card Settlement"]


def test_the_clearing_choice_posts_there_and_a_refund_still_asks_among_the_bank_accounts_only(fresh):
    engine, owner = fresh
    _books(engine, owner)
    _approve(engine, owner, door.act(engine, "add_bank_account", {"name": "Checking"}, owner))
    refused = _ask(engine, owner, "record_payment", {"customer": CUSTOMER, "amount": "150.00"})
    third = refused["choices"][2]
    assert third == {"label": "1175 Card Settlement", "fields": {"account": "1175"}}
    card = door.act(engine, "record_payment", {"customer": CUSTOMER, "amount": "150.00", **third["fields"]}, owner)
    assert card["kind"] == "card", card
    assert {r["label"]: r["value"] for r in card["rows"]}["Account"] == "1175 Card Settlement"
    posted = _approve(engine, owner, card)
    assert {ln["account"]: ln["amount"] for ln in _ledger_lines(posted) if ln["side"] == "debit"} == {
        "1175": "150.00"}
    # 60.00 of the payment is credit the customer holds: its refund asks among the bank accounts only
    refused = _ask(engine, owner, "refund_customer", {"customer": CUSTOMER, "amount": "60.00"})
    assert refused["text"] == "Which account did the money come from: 1100 Bank, 1110 Checking?"
    assert [c["label"] for c in refused["choices"]] == ["1100 Bank", "1110 Checking"]

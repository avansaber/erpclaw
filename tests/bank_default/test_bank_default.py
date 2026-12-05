"""With no bank account named, the engine takes the default one.

Through the door on fresh made-up books: two bank accounts via
add_bank_account, the second with make_default true, so the default is 1120.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books

from erpclaw_core import db, door
from erpclaw_core import models as m
from erpclaw_core import setup


@pytest.fixture
def fresh():
    eng = empty_books()
    try:
        setup.create_company(eng, "Fresh Co")
        db.mark_demo(eng)
        yield eng, door.person(eng)
    finally:
        drop_everything(eng)
        eng.dispose()


def _approve(engine, owner, card):
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _add_banks(engine, owner, default_second=True):
    first = _approve(engine, owner, door.act(
        engine, "add_bank_account", {"name": "Checking"}, owner))
    assert first["text"] == "Added 1110 Checking.", first
    fields = {"name": "Savings ..4421", "account_no": "..4421"}
    if default_second:
        fields["make_default"] = True
    second = _approve(engine, owner, door.act(
        engine, "add_bank_account", fields, owner))
    assert second["text"] == "Added 1120 Savings ..4421.", second
    return first, second


def _ledger_lines(posted):
    return [line for posting in posted["ledger"] for line in posting["lines"]]


def _filled(card):
    return {(e["field"], e["value"], e["why"]): e for e in card["filled_in"]}


def test_1_pay_supplier_takes_default(fresh):
    engine, owner = fresh
    _add_banks(engine, owner)
    _approve(engine, owner, door.act(engine, "add_supplier", {"name": "City Power"}, owner))
    _approve(engine, owner, door.act(engine, "record_opening_position", {
        "supplier_lines": [{"supplier": "City Power", "amount": "250.00"}]}, owner))
    card = door.act(engine, "pay_supplier", {
        "supplier": "City Power", "amount": "250.00"}, owner)
    assert card["kind"] == "card", card
    assert ("pay_from", "1120 Savings ..4421", "default_account") in _filled(card), card["filled_in"]
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert sorted(_ledger_lines(posted), key=lambda ln: (ln["account"], ln["side"])) == [
        {"account": "1120", "name": "Savings ..4421", "side": "credit",
         "amount": "250.00", "party": None},
        {"account": "2100", "name": "Accounts Payable", "side": "debit",
         "amount": "250.00", "party": "City Power"}]


def test_2_record_payment_takes_default(fresh):
    engine, owner = fresh
    _add_banks(engine, owner)
    _approve(engine, owner, door.act(engine, "add_customer", {"name": "Bright Dental"}, owner))
    _approve(engine, owner, door.act(engine, "add_item", {
        "name": "Cleaning", "price": "90.00", "unit": "each", "kind": "service"}, owner))
    _approve(engine, owner, door.act(engine, "create_invoice", {
        "customer": "Bright Dental", "items": [{"item": "Cleaning", "quantity": "1"}]}, owner))
    card = door.act(engine, "record_payment", {
        "customer": "Bright Dental", "amount": "90.00"}, owner)
    assert card["kind"] == "card", card
    assert ("account", "1120 Savings ..4421", "default_account") in _filled(card), card["filled_in"]
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert sorted(_ledger_lines(posted), key=lambda ln: (ln["account"], ln["side"])) == [
        {"account": "1120", "name": "Savings ..4421", "side": "debit",
         "amount": "90.00", "party": None},
        {"account": "1200", "name": "Accounts Receivable", "side": "credit",
         "amount": "90.00", "party": "Bright Dental"}]


def test_3_opening_takes_default(fresh):
    engine, owner = fresh
    _add_banks(engine, owner)
    card = door.act(engine, "record_opening_position", {
        "bank_lines": [{"amount": "4200.00"}],
        "customer_lines": [{"customer": "Acme Corporation", "amount": "600.00"}]}, owner)
    assert card["kind"] == "card", card
    assert ("bank_lines.0.account", "1120 Savings ..4421", "default_account") in _filled(card), card["filled_in"]
    rows = {row["label"]: row for row in card["rows"]}
    assert rows["Savings ..4421"]["amounts"] == ["4200.00"]
    assert rows["Total starting value"]["amounts"] == ["4800.00"]
    assert rows["Opening balance (owner's equity)"]["amounts"] == ["4800.00"]
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert sorted(_ledger_lines(posted), key=lambda ln: (ln["account"], ln["side"])) == [
        {"account": "1120", "name": "Savings ..4421", "side": "debit",
         "amount": "4200.00", "party": None},
        {"account": "1200", "name": "Accounts Receivable", "side": "debit",
         "amount": "600.00", "party": "Acme Corporation"},
        {"account": "3900", "name": "Opening Balance Equity", "side": "credit",
         "amount": "4800.00", "party": None}]


def test_4_no_default_single_ambiguous_named(fresh):
    engine, owner = fresh
    _approve(engine, owner, door.act(engine, "add_supplier", {"name": "City Power"}, owner))
    _approve(engine, owner, door.act(engine, "add_customer", {"name": "Bright Dental"}, owner))
    _approve(engine, owner, door.act(engine, "add_item", {
        "name": "Cleaning", "price": "90.00", "unit": "each", "kind": "service"}, owner))
    # One account is taken silently: 1100 Bank, the only one, with today's text.
    _approve(engine, owner, door.act(engine, "record_bill", {
        "supplier": "City Power",
        "lines": [{"account": "Electricity", "amount": "500.00"}]}, owner))
    card = door.act(engine, "pay_supplier", {
        "supplier": "City Power", "amount": "250.00"}, owner)
    assert card["kind"] == "card", card
    assert card["filled_in"] == [
        {"field": "date", "value": card["filled_in"][0]["value"], "why": "today",
         "text": f"{card['filled_in'][0]['value']}: you did not send date, so today is used."},
        {"field": "pay_from", "value": "1100 Bank", "why": "only_one",
         "text": "1100 Bank: you did not name an account, and it is the only bank account."}]
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    # Two accounts refuse account_ambiguous with today's text, byte-identical.
    _approve(engine, owner, door.act(
        engine, "add_bank_account", {"name": "Checking"}, owner))
    refused = door.act(engine, "pay_supplier", {
        "supplier": "City Power", "amount": "10.00"}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "account_ambiguous", refused
    assert refused["text"] == "Which account should the money come from? 1100 Bank, 1110 Checking"
    assert refused["field"] == "pay_from"
    _approve(engine, owner, door.act(engine, "create_invoice", {
        "customer": "Bright Dental", "items": [{"item": "Cleaning", "quantity": "1"}]}, owner))
    refused = door.act(engine, "record_payment", {
        "customer": "Bright Dental", "amount": "90.00"}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "account_ambiguous", refused
    assert refused["text"] == "Which account did the money go into: 1100 Bank, 1110 Checking?"
    refused = door.act(engine, "record_opening_position", {
        "bank_lines": [{"amount": "100.00"}]}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "account_ambiguous", refused
    assert refused["text"] == ("Which bank or cash account holds the starting figure? "
                               "1100 Bank, 1110 Checking")
    # Named accounts resolve as today, including cash.
    _approve(engine, owner, door.act(engine, "add_cash_account", {}, owner))
    card = door.act(engine, "pay_supplier", {
        "supplier": "City Power", "amount": "10.00", "pay_from": "cash"}, owner)
    assert card["kind"] == "card", card
    assert [e for e in card["filled_in"] if e["field"] == "pay_from"] == [
        {"field": "pay_from", "value": "1120 Cash on Hand", "why": "read_as",
         "text": "'cash' was read as 1120 Cash on Hand."}]
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert {ln["account"] for ln in _ledger_lines(posted)} == {"2100", "1120"}
    card = door.act(engine, "pay_supplier", {
        "supplier": "City Power", "amount": "10.00", "pay_from": "1100"}, owner)
    assert card["kind"] == "card", card
    assert [e for e in card["filled_in"] if e["field"] == "pay_from"] == []


def test_5_bank_off_falls_back(fresh):
    engine, owner = fresh
    _add_banks(engine, owner)
    _approve(engine, owner, door.act(engine, "add_supplier", {"name": "City Power"}, owner))
    _approve(engine, owner, door.act(engine, "add_customer", {"name": "Bright Dental"}, owner))
    _approve(engine, owner, door.act(engine, "add_item", {
        "name": "Cleaning", "price": "90.00", "unit": "each", "kind": "service"}, owner))
    _approve(engine, owner, door.act(engine, "record_bill", {
        "supplier": "City Power",
        "lines": [{"account": "Electricity", "amount": "250.00"}]}, owner))
    _approve(engine, owner, door.act(engine, "create_invoice", {
        "customer": "Bright Dental", "items": [{"item": "Cleaning", "quantity": "1"}]}, owner))
    from erpclaw_core.plugins import disable_plugin, enable_plugin

    with engine.begin() as conn:
        disable_plugin(conn, "bank_feeds")  # it depends on bank, so it goes off first
        disable_plugin(conn, "bank")
    # Unnamed paths fall back to today's rule: three live bank leaves refuse.
    for action, fields in (
        ("pay_supplier", {"supplier": "City Power", "amount": "10.00"}),
        ("record_payment", {"customer": "Bright Dental", "amount": "10.00"}),
        ("record_opening_position", {"bank_lines": [{"amount": "10.00"}]})):
        refused = door.act(engine, action, dict(fields), owner)
        assert refused["kind"] == "refusal", (action, refused)
        assert refused["code"] == "account_ambiguous", (action, refused)
    # Named paths still resolve.
    card = door.act(engine, "pay_supplier", {
        "supplier": "City Power", "amount": "10.00", "pay_from": "1100"}, owner)
    assert card["kind"] == "card", card
    with engine.begin() as conn:
        enable_plugin(conn, "bank")
        enable_plugin(conn, "bank_feeds")  # back on after bank, which it needs

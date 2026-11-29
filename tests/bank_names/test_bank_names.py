"""Bank and cash account names fit by word and by the rule that drops each said word no row holds, and the card says how a name was read.

Through the door on fresh made-up books.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select, update

from conftest import drop_everything, empty_books

from erpclaw_core import db, door
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.common import company_ctx
from erpclaw_usa.seed import apply_usa_chart

CSV = (Path(__file__).parent.parent / "bank" / "fixtures" / "sample.csv").read_text()


@pytest.fixture
def fresh():
    eng = empty_books()
    try:
        cid = setup.create_company(eng, "Fresh Co")
        db.mark_demo(eng)
        yield eng, door.person(eng), cid
    finally:
        drop_everything(eng)
        eng.dispose()


def _approve(engine, owner, card):
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _add_bank(engine, owner, name, account_no=None):
    fields = {"name": name}
    if account_no is not None:
        fields["account_no"] = account_no
    return _approve(engine, owner, door.act(engine, "add_bank_account", fields, owner))


def _owe_supplier(engine, owner):
    _approve(engine, owner, door.act(engine, "add_supplier", {"name": "City Power"}, owner))
    _approve(engine, owner, door.act(engine, "record_bill", {
        "supplier": "City Power",
        "lines": [{"account": "Electricity", "amount": "500.00"}]}, owner))


def _pay_from_entries(card):
    return [e for e in card["filled_in"] if e["field"] == "pay_from"]


def _checking_savings(engine, owner):
    _owe_supplier(engine, owner)
    first = _add_bank(engine, owner, "Checking")
    assert first["text"] == "Added 1110 Checking.", first
    second = _add_bank(engine, owner, "Savings ..4421", "..4421")
    assert second["text"] == "Added 1120 Savings ..4421.", second


def test_step0_name_number_and_number_name_match_with_no_note(fresh):
    engine, owner, _cid = fresh
    _checking_savings(engine, owner)
    for said in ("Checking", "1110", "1110 Checking"):
        card = door.act(engine, "pay_supplier", {
            "supplier": "City Power", "amount": "10.00", "pay_from": said}, owner)
        assert card["kind"] == "card", (said, card)
        assert _pay_from_entries(card) == [], (said, card["filled_in"])


def test_step1_one_fit_matches_with_its_note(fresh):
    engine, owner, _cid = fresh
    _checking_savings(engine, owner)
    card = door.act(engine, "pay_supplier", {
        "supplier": "City Power", "amount": "10.00", "pay_from": "savings"}, owner)
    assert card["kind"] == "card", card
    assert _pay_from_entries(card) == [
        {"field": "pay_from", "value": "1120 Savings ..4421", "why": "read_as",
         "text": "'savings' was read as 1120 Savings ..4421."}]


def test_step1_several_fits_refuse_ambiguous_with_those_choices(fresh):
    engine, owner, _cid = fresh
    _checking_savings(engine, owner)
    third = _add_bank(engine, owner, "Savings ..7788", "..7788")
    assert third["text"] == "Added 1130 Savings ..7788.", third
    refused = door.act(engine, "pay_supplier", {
        "supplier": "City Power", "amount": "10.00", "pay_from": "savings"}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "account_ambiguous", refused
    assert refused["text"] == ("Which account did you mean by 'savings'? "
                               "1120 Savings ..4421, 1130 Savings ..7788"), refused
    assert refused["field"] == "pay_from", refused
    assert refused["choices"] == [
        {"label": "1120 Savings ..4421", "fields": {"pay_from": "1120 Savings ..4421"}},
        {"label": "1130 Savings ..7788", "fields": {"pay_from": "1130 Savings ..7788"}}], refused


def test_m1_one_fit_matches_with_its_note(fresh):
    engine, owner, _cid = fresh
    _checking_savings(engine, owner)
    card = door.act(engine, "pay_supplier", {
        "supplier": "City Power", "amount": "10.00", "pay_from": "savings account"}, owner)
    assert card["kind"] == "card", card
    assert _pay_from_entries(card) == [
        {"field": "pay_from", "value": "1120 Savings ..4421", "why": "read_as",
         "text": "'savings account' was read as 1120 Savings ..4421."}]


def test_m1_several_fits_refuse_ambiguous_with_those_choices(fresh):
    engine, owner, _cid = fresh
    _checking_savings(engine, owner)
    _add_bank(engine, owner, "Savings ..7788", "..7788")
    refused = door.act(engine, "pay_supplier", {
        "supplier": "City Power", "amount": "10.00", "pay_from": "the savings account"}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "account_ambiguous", refused
    assert refused["text"] == ("Which account did you mean by 'the savings account'? "
                               "1120 Savings ..4421, 1130 Savings ..7788"), refused
    assert refused["field"] == "pay_from", refused
    assert refused["choices"] == [
        {"label": "1120 Savings ..4421", "fields": {"pay_from": "1120 Savings ..4421"}},
        {"label": "1130 Savings ..7788", "fields": {"pay_from": "1130 Savings ..7788"}}], refused


def test_m1_none_refuses_unknown_with_every_live_row(fresh):
    engine, owner, _cid = fresh
    _checking_savings(engine, owner)
    refused = door.act(engine, "pay_supplier", {
        "supplier": "City Power", "amount": "10.00", "pay_from": "bank savings"}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "account_unknown", refused
    assert refused["text"] == ("Which account did you mean by 'bank savings'? "
                               "1100 Bank, 1110 Checking, 1120 Savings ..4421"), refused
    assert refused["field"] == "pay_from", refused
    assert refused["choices"] == [
        {"label": "1100 Bank", "fields": {"pay_from": "1100 Bank"}},
        {"label": "1110 Checking", "fields": {"pay_from": "1110 Checking"}},
        {"label": "1120 Savings ..4421", "fields": {"pay_from": "1120 Savings ..4421"}}], refused


def test_word_naming_another_account_is_not_dropped(fresh):
    engine, owner, _cid = fresh
    _checking_savings(engine, owner)
    refused = door.act(engine, "pay_supplier", {
        "supplier": "City Power", "amount": "10.00", "pay_from": "checking savings"}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "account_unknown", refused
    assert refused["text"] == ("Which account did you mean by 'checking savings'? "
                               "1100 Bank, 1110 Checking, 1120 Savings ..4421"), refused
    assert [c["label"] for c in refused["choices"]] == [
        "1100 Bank", "1110 Checking", "1120 Savings ..4421"], refused


def test_tie_between_two_accounts_lists_only_those_two(fresh):
    engine, owner, _cid = fresh
    _owe_supplier(engine, owner)
    _add_bank(engine, owner, "Main Savings")
    _add_bank(engine, owner, "Main Checking")
    refused = door.act(engine, "pay_supplier", {
        "supplier": "City Power", "amount": "10.00", "pay_from": "main"}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "account_ambiguous", refused
    assert refused["text"] == ("Which account did you mean by 'main'? "
                               "1110 Main Savings, 1120 Main Checking"), refused
    assert refused["choices"] == [
        {"label": "1110 Main Savings", "fields": {"pay_from": "1110 Main Savings"}},
        {"label": "1120 Main Checking", "fields": {"pay_from": "1120 Main Checking"}}], refused


def test_no_such_account_refuses_unknown(fresh):
    engine, owner, _cid = fresh
    _checking_savings(engine, owner)
    refused = door.act(engine, "pay_supplier", {
        "supplier": "City Power", "amount": "10.00", "pay_from": "no such account"}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "account_unknown", refused
    assert refused["text"] == ("Which account did you mean by 'no such account'? "
                               "1100 Bank, 1110 Checking, 1120 Savings ..4421"), refused
    assert [c["label"] for c in refused["choices"]] == [
        "1100 Bank", "1110 Checking", "1120 Savings ..4421"], refused


def test_cash_fits_bank_type_cash_on_hand(fresh):
    engine, owner, _cid = fresh
    _owe_supplier(engine, owner)
    posted = _approve(engine, owner, door.act(engine, "add_cash_account", {}, owner))
    assert posted["text"] == "Added 1110 Cash on Hand.", posted
    card = door.act(engine, "pay_supplier", {
        "supplier": "City Power", "amount": "10.00", "pay_from": "cash"}, owner)
    assert card["kind"] == "card", card
    assert _pay_from_entries(card) == [
        {"field": "pay_from", "value": "1110 Cash on Hand", "why": "read_as",
         "text": "'cash' was read as 1110 Cash on Hand."}]
    whole = door.act(engine, "pay_supplier", {
        "supplier": "City Power", "amount": "10.00", "pay_from": "Cash on Hand"}, owner)
    assert whole["kind"] == "card", whole
    assert _pay_from_entries(whole) == [], whole["filled_in"]


def _usa_books(engine, cid):
    with engine.begin() as conn:
        out = apply_usa_chart(company_ctx(conn, company_id=cid))
    assert out == {"accounts": 54}, out
    with engine.connect() as conn:
        row = conn.execute(select(m.account).where(
            m.account.c.company_id == cid, m.account.c.number == "1110")).mappings().one()
        assert (row["name"], row["account_type"]) == ("Cash on Hand", "cash"), dict(row)


def test_cash_fits_cash_type_cash_on_hand(fresh):
    engine, owner, cid = fresh
    _usa_books(engine, cid)
    card = door.act(engine, "import_statement", {
        "account": "cash", "file_name": "january.csv", "content": CSV}, owner)
    assert card["kind"] == "card", card
    assert card["filled_in"] == [
        {"field": "account", "value": "1110 Cash on Hand", "why": "read_as",
         "text": "'cash' was read as 1110 Cash on Hand."},
        {"field": "date_format", "value": "%Y-%m-%d", "why": "read_from_file",
         "text": "%Y-%m-%d: you did not send date_format; the file's first date 2026-01-05 "
                 "is YYYY-MM-DD, so the file is read as ISO."}]
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"].startswith("Imported 3 lines from january.csv into 1110 Cash on Hand."), posted


def test_nothing_said_takes_only_bank_leaf_with_cash_type_present(fresh):
    engine, owner, cid = fresh
    _usa_books(engine, cid)
    _owe_supplier(engine, owner)
    card = door.act(engine, "pay_supplier", {
        "supplier": "City Power", "amount": "10.00"}, owner)
    assert card["kind"] == "card", card
    assert _pay_from_entries(card) == [
        {"field": "pay_from", "value": "1100 Bank", "why": "only_one",
         "text": "1100 Bank: you did not name an account, and it is the only bank account."}]


def test_frozen_fit_refuses_frozen(fresh):
    engine, owner, cid = fresh
    _checking_savings(engine, owner)
    with engine.begin() as conn:
        res = conn.execute(update(m.account).where(
            m.account.c.company_id == cid, m.account.c.number == "1120").values(frozen=True))
        assert res.rowcount == 1
    refused = door.act(engine, "pay_supplier", {
        "supplier": "City Power", "amount": "10.00", "pay_from": "savings"}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "account_frozen", refused
    assert refused["text"] == "1120 Savings ..4421 is frozen.", refused


def test_note_on_import_statement_card(fresh):
    engine, owner, _cid = fresh
    _add_bank(engine, owner, "Savings ..4421", "..4421")
    card = door.act(engine, "import_statement", {
        "account": "savings", "file_name": "january.csv", "content": CSV}, owner)
    assert card["kind"] == "card", card
    assert card["filled_in"] == [
        {"field": "account", "value": "1110 Savings ..4421", "why": "read_as",
         "text": "'savings' was read as 1110 Savings ..4421."},
        {"field": "date_format", "value": "%Y-%m-%d", "why": "read_from_file",
         "text": "%Y-%m-%d: you did not send date_format; the file's first date 2026-01-05 "
                 "is YYYY-MM-DD, so the file is read as ISO."}]


def _reconcile_books(engine, owner):
    _add_bank(engine, owner, "Savings ..4421", "..4421")
    _approve(engine, owner, door.act(engine, "add_supplier", {"name": "City Power"}, owner))
    _approve(engine, owner, door.act(engine, "add_customer", {"name": "Bright Dental"}, owner))
    _approve(engine, owner, door.act(engine, "record_opening_position", {
        "bank_lines": [{"account": "1110", "amount": "5000.00"}],
        "supplier_lines": [{"supplier": "City Power", "amount": "262.00"}]}, owner))
    _approve(engine, owner, door.act(engine, "record_payment", {
        "customer": "Bright Dental", "amount": "270.00",
        "date": "2026-01-05", "account": "1110"}, owner))
    _approve(engine, owner, door.act(engine, "pay_supplier", {
        "supplier": "City Power", "amount": "250.00",
        "date": "2026-01-12", "pay_from": "1110"}, owner))
    _approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1110", "file_name": "january.csv", "content": CSV}, owner))


def test_note_on_reconcile_account_card(fresh):
    engine, owner, _cid = fresh
    _reconcile_books(engine, owner)
    card = door.act(engine, "reconcile_account", {
        "account": "savings account", "statement": "january.csv",
        "statement_date": "2026-01-31", "closing_balance": "5008.00"}, owner)
    assert card["kind"] == "card", card
    assert card["filled_in"] == [
        {"field": "account", "value": "1110 Savings ..4421", "why": "read_as",
         "text": "'savings account' was read as 1110 Savings ..4421."}]


def test_pay_supplier_approved_after_fit_posts_from_that_account(fresh):
    engine, owner, _cid = fresh
    _checking_savings(engine, owner)
    card = door.act(engine, "pay_supplier", {
        "supplier": "City Power", "amount": "10.00", "pay_from": "savings"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert sorted(posted["ledger"][0]["lines"], key=lambda ln: (ln["account"], ln["side"])) == [
        {"account": "1120", "name": "Savings ..4421", "side": "credit",
         "amount": "10.00", "party": None},
        {"account": "2100", "name": "Accounts Payable", "side": "debit",
         "amount": "10.00", "party": "City Power"}]

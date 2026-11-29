"""A typed bank/cash name matches the books' records only, never the words.

Through the door on fresh made-up books.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select, update

from conftest import drop_everything, empty_books

from erpclaw_core import accounts, db, door
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.common import company_ctx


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


def _rename_bank_to_main_checking(engine, cid):
    with engine.begin() as conn:
        res = conn.execute(update(m.account).where(
            m.account.c.company_id == cid, m.account.c.number == "1100").values(name="Main Checking"))
        assert res.rowcount == 1


def test_opening_bank_word_with_no_bank_record_gives_choices(fresh):
    engine, owner, cid = fresh
    _rename_bank_to_main_checking(engine, cid)
    with engine.connect() as conn:
        names = [r["name"] for r in conn.execute(select(m.account).where(
            m.account.c.company_id == cid)).mappings()]
    assert "Bank" not in names and "bank" not in [n.lower() for n in names]
    refused = door.act(engine, "record_opening_position", {
        "bank_lines": [{"account": "bank", "amount": "100.00"}]}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "account_unknown", refused
    assert refused["choices"], refused
    assert refused["field"] == "account", refused


def test_opening_cash_word_with_no_cash_record_gives_choices(fresh):
    engine, owner, cid = fresh
    with engine.connect() as conn:
        names = [r["name"] for r in conn.execute(select(m.account).where(
            m.account.c.company_id == cid)).mappings()]
    assert not any("cash" in n.lower() for n in names)
    refused = door.act(engine, "record_opening_position", {
        "bank_lines": [{"account": "cash", "amount": "100.00"}]}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "account_unknown", refused
    assert refused["choices"], refused
    assert refused["field"] == "account", refused


def test_opening_bank_name_matches_bank_record(fresh):
    engine, owner, _cid = fresh
    card = door.act(engine, "record_opening_position", {
        "bank_lines": [{"account": "Bank", "amount": "100.00"}]}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert {ln["account"] for ln in posted["ledger"][0]["lines"]} >= {"1100"}


def test_opening_cash_on_hand_name_matches_cash_record(fresh):
    engine, owner, _cid = fresh
    _approve(engine, owner, door.act(engine, "add_cash_account", {}, owner))
    card = door.act(engine, "record_opening_position", {
        "bank_lines": [{"account": "Cash on Hand", "amount": "100.00"}]}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert {ln["account"] for ln in posted["ledger"][0]["lines"]} >= {"1110"}


def test_opening_cash_word_matches_cash_on_hand_record(fresh):
    engine, owner, _cid = fresh
    _approve(engine, owner, door.act(engine, "add_cash_account", {}, owner))
    card = door.act(engine, "record_opening_position", {
        "bank_lines": [{"account": "cash", "amount": "100.00"}]}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert {ln["account"] for ln in posted["ledger"][0]["lines"]} >= {"1110"}


def test_add_bank_account_cash_allowed_when_no_exact_cash_record(fresh):
    engine, owner, _cid = fresh
    card = door.act(engine, "add_bank_account", {"name": "cash"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "Added 1110 cash.", posted


def test_add_bank_account_cash_allowed_when_only_cash_on_hand_exists(fresh):
    engine, owner, _cid = fresh
    _approve(engine, owner, door.act(engine, "add_cash_account", {}, owner))
    card = door.act(engine, "add_bank_account", {"name": "cash"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "Added 1120 cash.", posted


def test_add_bank_account_cash_refused_when_exact_cash_exists(fresh):
    engine, owner, cid = fresh
    with engine.begin() as conn:
        accounts.create_account(company_ctx(conn, company_id=cid), number="1110",
                                name="Cash", root="asset", parent="1000", account_type="bank")
    refused = door.act(engine, "add_bank_account", {"name": "cash"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "bank_account_exists"), refused
    assert refused["field"] == "name", refused

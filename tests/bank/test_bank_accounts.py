"""Add a bank account, on fresh made-up books through the door."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books

from erpclaw_bank import tables as t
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


def _add_cash(engine, owner):
    card = door.act(engine, "add_cash_account", {}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "Added 1110 Cash on Hand."
    return posted


def _rows(card):
    return {row["label"]: row for row in card["rows"]}


def _account(engine, number):
    with engine.connect() as conn:
        row = conn.execute(select(m.account).where(m.account.c.number == number)).mappings().first()
        return None if row is None else dict(row)


def test_worked_example_card_approve_leaf_detail_audit_and_no_posting(fresh):
    engine, owner = fresh
    _add_cash(engine, owner)
    card = door.act(engine, "add_bank_account",
                    {"name": "Savings ··4421", "account_no": "··4421"}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Add a bank account"
    rows = _rows(card)
    assert rows["Account"]["value"] == "1120 Savings ··4421"
    assert rows["Account no"]["value"] == "··4421"
    assert rows["Default"]["value"] == "No"
    assert "Bank" not in rows
    assert "IBAN" not in rows
    assert all(row["amounts"] == [] for row in card["rows"])
    assert card["books"] == [{"text": "Nothing is posted; this only adds the account.", "amount": None}]
    assert card["filled_in"] == [{"field": "number", "value": "1120", "why": "first_free",
                                  "text": "1120: the first free number from 1110 in steps of 10."}]
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "Added 1120 Savings ··4421."
    assert posted["ledger"] == []
    leaf = _account(engine, "1120")
    assert leaf is not None
    assert (leaf["name"], leaf["root_type"], leaf["account_type"]) == ("Savings ··4421", "asset", "bank")
    assert (leaf["normal_side"], leaf["is_group"], leaf["frozen"]) == ("debit", False, False)
    with engine.connect() as conn:
        parent = dict(conn.execute(select(m.account).where(
            m.account.c.id == leaf["parent_id"])).mappings().one())
        assert parent["number"] == "1000"
        detail = dict(conn.execute(select(t.detail).where(
            t.detail.c.account_id == leaf["id"])).mappings().one())
        assert detail["bank_name"] is None
        assert detail["account_no"] == "··4421"
        assert detail["iban_compact"] is None and detail["iban_display"] is None
        assert detail["is_default"] is False
        assert detail["operation_key"]
        audits = list(conn.execute(select(m.audit_log).where(
            m.audit_log.c.action == "add_bank_account")).mappings())
        assert len(audits) == 1
        assert audits[0]["document_type"] == "account" and audits[0]["document_id"] == leaf["id"]
        assert conn.execute(select(m.posting.c.id)).first() is None


def test_iban_shown_grouped_and_stored_compact_and_display(fresh):
    engine, owner = fresh
    _add_cash(engine, owner)
    card = door.act(engine, "add_bank_account",
                    {"name": "Savings ··4421", "iban": "DE89370400440532013000"}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Account"]["value"] == "1120 Savings ··4421"
    assert rows["IBAN"]["value"] == "DE89 3704 0044 0532 0130 00"
    assert rows["Default"]["value"] == "No"
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    leaf = _account(engine, "1120")
    with engine.connect() as conn:
        detail = dict(conn.execute(select(t.detail).where(
            t.detail.c.account_id == leaf["id"])).mappings().one())
        assert detail["iban_compact"] == "DE89370400440532013000"
        assert detail["iban_display"] == "DE89 3704 0044 0532 0130 00"


def test_invalid_iban_refuses_and_reuse_names_first_account(fresh):
    engine, owner = fresh
    _add_cash(engine, owner)
    refused = door.act(engine, "add_bank_account", {"name": "Bad IBAN", "iban": "NOTANIBAN"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "bank_iban_invalid"), refused
    assert refused["text"] == "That IBAN does not check out."
    first = door.act(engine, "add_bank_account",
                     {"name": "Savings ··4421", "iban": "DE89370400440532013000"}, owner)
    assert first["kind"] == "card", first
    assert door.approve(engine, first["card_id"], first["digest"], owner)["kind"] == "posted"
    reuse = door.act(engine, "add_bank_account",
                     {"name": "Other Savings", "iban": "DE89370400440532013000"}, owner)
    assert (reuse["kind"], reuse["code"]) == ("refusal", "bank_iban_used"), reuse
    assert reuse["text"] == "That IBAN is already on 1120 Savings ··4421."


def test_colliding_names_and_blank_name_refuse(fresh):
    engine, owner = fresh
    _add_cash(engine, owner)
    first = door.act(engine, "add_bank_account",
                     {"name": "Savings ··4421", "account_no": "··4421"}, owner)
    assert first["kind"] == "card", first
    assert door.approve(engine, first["card_id"], first["digest"], owner)["kind"] == "posted"
    for name in ("savings 4421", "1120", "1120 Savings ··4421"):
        refused = door.act(engine, "add_bank_account", {"name": name}, owner)
        assert (refused["kind"], refused["code"]) == ("refusal", "bank_account_exists"), (name, refused)
    blank = door.act(engine, "add_bank_account", {"name": ""}, owner)
    assert (blank["kind"], blank["code"]) == ("refusal", "bank_name_missing"), blank
    assert blank["text"] == "What should the account be called?"
    spaces = door.act(engine, "add_bank_account", {"name": "   "}, owner)
    assert (spaces["kind"], spaces["code"]) == ("refusal", "bank_name_missing"), spaces


def test_default_replaces_old_on_approve(fresh):
    engine, owner = fresh
    _add_cash(engine, owner)
    card_a = door.act(engine, "add_bank_account", {"name": "Savings A", "make_default": True}, owner)
    assert card_a["kind"] == "card", card_a
    assert _rows(card_a)["Account"]["value"] == "1120 Savings A"
    assert _rows(card_a)["Default"]["value"] == "Yes"
    assert door.approve(engine, card_a["card_id"], card_a["digest"], owner)["kind"] == "posted"
    with engine.connect() as conn:
        leaf_a = dict(conn.execute(select(m.account).where(
            m.account.c.number == "1120")).mappings().one())
        detail_a = dict(conn.execute(select(t.detail).where(
            t.detail.c.account_id == leaf_a["id"])).mappings().one())
        assert detail_a["is_default"] is True
    card_b = door.act(engine, "add_bank_account", {"name": "Savings B", "make_default": True}, owner)
    assert card_b["kind"] == "card", card_b
    assert _rows(card_b)["Account"]["value"] == "1130 Savings B"
    assert _rows(card_b)["Default"]["value"] == "Yes — replaces 1120 Savings A as default"
    assert door.approve(engine, card_b["card_id"], card_b["digest"], owner)["kind"] == "posted"
    with engine.connect() as conn:
        leaf_b = dict(conn.execute(select(m.account).where(
            m.account.c.number == "1130")).mappings().one())
        detail_b = dict(conn.execute(select(t.detail).where(
            t.detail.c.account_id == leaf_b["id"])).mappings().one())
        assert detail_b["is_default"] is True
        detail_a = dict(conn.execute(select(t.detail).where(
            t.detail.c.account_id == leaf_a["id"])).mappings().one())
        assert detail_a["is_default"] is False

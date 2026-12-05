"""Set up online payments: the four accounts with their roles, each provider's settings."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books

from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_payments import settings as pay_settings
from erpclaw_payments import tables as t

WANTED = (
    ("1195", "Stripe Clearing", "provider_clearing", "1000", "asset"),
    ("1196", "PayPal Clearing", "provider_clearing", "1000", "asset"),
    ("6310", "Provider Fees", "provider_fees", "6000", "expense"),
    ("6320", "Chargebacks", "provider_chargebacks", "6000", "expense"),
)


@pytest.fixture
def books():
    eng = empty_books()
    try:
        setup.create_company(eng, "Stark Manufacturing")
        db.mark_demo(eng)
        owner = door.person(eng)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _act(engine, owner, action, fields):
    card = door.act(engine, action, dict(fields), owner)
    assert card["kind"] == "card", card
    done = door.approve(engine, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    return card, done


def _account(engine, number):
    with engine.connect() as conn:
        row = conn.execute(select(m.account).where(m.account.c.number == number)).mappings().first()
        return None if row is None else dict(row)


def _settings(engine):
    with engine.connect() as conn:
        return {r["provider"]: dict(r) for r in
                conn.execute(select(t.setting)).mappings().all()}


def _rows(card):
    return {row["label"]: row["value"] for row in card["rows"]}


def test_setup_makes_four_rows_and_settings(books):
    engine, owner = books
    _act(engine, owner, "add_bank_account",
         {"name": "Savings 4421", "bank": "First Bank", "account_no": "4421", "make_default": True})
    assert _account(engine, "1110") is not None
    card = door.act(engine, "set_up_payments", {}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Set up online payments"
    rows = _rows(card)
    assert rows["1195 Stripe Clearing"] == "Made."
    assert rows["1196 PayPal Clearing"] == "Made."
    assert rows["6310 Provider Fees"] == "Made."
    assert rows["6320 Chargebacks"] == "Made."
    assert rows["Stripe"] == "Clearing 1195 Stripe Clearing; payouts to 1100 Bank."
    assert rows["PayPal"] == "Clearing 1196 PayPal Clearing; payouts to 1100 Bank."
    assert card["books"] == [{"text": "Nothing is posted.", "amount": None}]
    assert card["filled_in"] == [{
        "field": "payout_account", "value": "1100 Bank", "why": "first_bank",
        "text": "1100 Bank: the first bank account by number; name another with payout_account."}]
    assert all(row["amounts"] == [] for row in card["rows"])
    done = door.approve(engine, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    for number, name, role, group, root in WANTED:
        acc = _account(engine, number)
        assert acc is not None, number
        assert (acc["name"], acc["account_type"], acc["root_type"], acc["normal_side"],
                acc["is_group"], acc["frozen"]) == (name, role, root, "debit", False, False)
        with engine.connect() as conn:
            parent = conn.execute(select(m.account).where(
                m.account.c.id == acc["parent_id"])).mappings().one()
        assert (parent["number"], parent["is_group"]) == (group, True)
    settings = _settings(engine)
    assert set(settings) == {"stripe", "paypal"}
    assert (settings["stripe"]["clearing_account_id"], settings["stripe"]["sandbox"]) == (
        _account(engine, "1195")["id"], False)
    assert (settings["paypal"]["clearing_account_id"], settings["paypal"]["sandbox"]) == (
        _account(engine, "1196")["id"], False)
    assert settings["stripe"]["payout_account_id"] == _account(engine, "1100")["id"]
    assert settings["paypal"]["payout_account_id"] == _account(engine, "1100")["id"]
    with engine.connect() as conn:
        audits = conn.execute(select(m.audit_log).where(
            m.audit_log.c.action == "set_up_payments")).mappings().all()
    assert len(audits) == 1


def test_second_run_changes_nothing(books):
    engine, owner = books
    _act(engine, owner, "set_up_payments", {})
    before_accounts = {n: _account(engine, n) for n, _, _, _, _ in WANTED}
    before_settings = _settings(engine)
    card = door.act(engine, "set_up_payments", {}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert [rows[f"{n} {name}"] for n, name, _, _, _ in WANTED] == ["Kept."] * 4
    done = door.approve(engine, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    assert {n: _account(engine, n) for n, _, _, _, _ in WANTED} == before_accounts
    after_settings = _settings(engine)
    assert set(after_settings) == set(before_settings)
    for provider, row in before_settings.items():
        for column in ("clearing_account_id", "payout_account_id", "sandbox", "set_at"):
            assert after_settings[provider][column] == row[column]


def test_taken_number_skipped_then_set_with_change_account(books):
    engine, owner = books
    _act(engine, owner, "add_account", {"name": "Old Clearing", "parent": "1000", "number": "1195"})
    card = door.act(engine, "set_up_payments", {}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["1195 Stripe Clearing"] == (
        "Skipped: 1195 Old Clearing holds this number. Give an account the role with "
        "change_account, then run this again.")
    assert rows["Stripe"] == "Not set up: 1195 Old Clearing holds this number."
    assert rows["PayPal"] == "Clearing 1196 PayPal Clearing; payouts to 1100 Bank."
    done = door.approve(engine, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    assert set(_settings(engine)) == {"paypal"}
    _act(engine, owner, "change_account",
         {"account": "1195", "role": "provider_clearing"})
    assert _account(engine, "1195")["account_type"] == "provider_clearing"
    _act(engine, owner, "set_up_payments", {"stripe_clearing": "1195"})
    settings = _settings(engine)
    assert settings["stripe"]["clearing_account_id"] == _account(engine, "1195")["id"]
    card = door.act(engine, "set_up_payments", {}, owner)
    assert _rows(card)["1195 Old Clearing"] == "Kept."


def test_existing_fee_holder_skips_6310(books):
    engine, owner = books
    _act(engine, owner, "add_account", {"name": "Provider Charges", "parent": "6000"})
    made = None
    with engine.connect() as conn:
        made = conn.execute(select(m.account).where(
            m.account.c.name == "Provider Charges")).mappings().one()
    _act(engine, owner, "change_account",
         {"account": made["number"], "role": "provider_fees"})
    card = door.act(engine, "set_up_payments", {}, owner)
    assert card["kind"] == "card", card
    assert _rows(card)["6310 Provider Fees"] == (
        f"Skipped: {made['number']} Provider Charges already holds the provider fees role.")
    done = door.approve(engine, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    assert _account(engine, "6310") is None
    assert set(_settings(engine)) == {"stripe", "paypal"}


def test_named_clearing_without_role_refused(books):
    engine, owner = books
    refused = door.act(engine, "set_up_payments", {"stripe_clearing": "1100"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "account_not_clearing"), refused
    assert refused["text"] == ("1100 Bank is not a clearing account: give it the role provider "
                               "clearing with change_account."), refused
    assert _account(engine, "1195") is None
    assert _settings(engine) == {}


def test_named_payout_and_sandbox_recorded(books):
    engine, owner = books
    _act(engine, owner, "add_bank_account",
         {"name": "Savings 4421", "bank": "First Bank", "account_no": "4421", "make_default": True})
    card = door.act(engine, "set_up_payments",
                    {"payout_account": "1110", "paypal_sandbox": True}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Stripe"] == "Clearing 1195 Stripe Clearing; payouts to 1110 Savings 4421."
    assert rows["PayPal"] == "Clearing 1196 PayPal Clearing; payouts to 1110 Savings 4421. Test keys."
    assert card["filled_in"] == []
    done = door.approve(engine, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    settings = _settings(engine)
    assert settings["stripe"]["payout_account_id"] == _account(engine, "1110")["id"]
    assert settings["paypal"]["payout_account_id"] == _account(engine, "1110")["id"]
    assert (settings["stripe"]["sandbox"], settings["paypal"]["sandbox"]) == (False, True)


def test_setting_and_role_account_helpers(books):
    engine, owner = books
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as got:
            pay_settings.setting(ctx, "stripe")
        assert (got.value.code, str(got.value.message)) == (
            "payments_not_set_up", "Online payments for Stripe are not set up. Run set_up_payments.")
        with pytest.raises(Refusal) as got:
            pay_settings.role_account(ctx, "provider_fees")
        assert (got.value.code, str(got.value.message)) == (
            "no_provider_fees_account", "These books have no provider fees account. "
            "Run set_up_payments, or give an account the role with change_account.")
        with pytest.raises(ValueError):
            pay_settings.setting(ctx, "no_such_provider")
    _act(engine, owner, "set_up_payments", {})
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        assert pay_settings.setting(ctx, "stripe")["clearing_account_id"] == (
            _account(engine, "1195")["id"])
        assert pay_settings.role_account(ctx, "provider_fees")["number"] == "6310"
        assert pay_settings.role_account(ctx, "provider_chargebacks")["number"] == "6320"

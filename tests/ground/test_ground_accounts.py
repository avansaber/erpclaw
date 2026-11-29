"""The shared account helpers: find by number or name, take a free number, create a leaf."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import accounts
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.common import Refusal, company_ctx


@pytest.fixture
def books():
    eng = empty_books()
    try:
        setup.create_company(eng, "Ground Co")
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


def test_find_account_returns_6000_for_its_number_and_its_name(books):
    with books.connect() as conn:
        ctx = company_ctx(conn)
        assert accounts.find_account(ctx, "6000")["number"] == "6000"
        assert accounts.find_account(ctx, "Expenses")["number"] == "6000"
        assert accounts.find_account(ctx, "  6000  ")["number"] == "6000"


@pytest.mark.parametrize("said", ["6000 Expenses", "Zzz"])
def test_find_account_refuses_unknown_names_with_choices(books, said):
    with books.connect() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as caught:
            accounts.find_account(ctx, said)
    assert caught.value.code == "account_unknown"
    assert caught.value.options  # every account name is a choice
    assert caught.value.data["field"] == "account"
    assert [c["label"] for c in caught.value.data["choices"]] == caught.value.options


def test_next_account_number_returns_the_first_free_number_and_skips_used(books):
    with books.begin() as conn:
        ctx = company_ctx(conn)
        assert accounts.next_account_number(ctx, 6010, 6990) == "6010"
        accounts.create_account(ctx, number="6010", name="Taken", root="expense", parent="6000",
                                account_type=None)
        assert accounts.next_account_number(ctx, 6010, 6990) == "6020"


def test_next_account_number_refuses_a_full_range(books):
    with books.connect() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as caught:  # 6100 is Rent on a fresh chart
            accounts.next_account_number(ctx, 6100, 6100)
        assert (caught.value.code, str(caught.value)) == (
            "account_number_full", "6100-6100 has no free account number.")
        with pytest.raises(Refusal) as caught:  # low above high
            accounts.next_account_number(ctx, 6020, 6010)
        assert (caught.value.code, str(caught.value)) == (
            "account_number_full", "6020-6010 has no free account number.")


def test_create_account_inserts_a_leaf_and_returns_its_row(books):
    with books.begin() as conn:
        ctx = company_ctx(conn)
        parent = accounts.find_account(ctx, "6000")
        row = accounts.create_account(ctx, number="6120", name="Test Leaf", root="expense", parent="6000",
                                      account_type=None)
        assert (row["number"], row["name"], row["root_type"], row["account_type"]) == (
            "6120", "Test Leaf", "expense", None)
        assert (row["parent_id"], row["is_group"], row["frozen"]) == (parent["id"], False, False)
        assert row["normal_side"] == "debit"  # the root default, from the table default
        stored = conn.execute(select(m.account).where(m.account.c.id == row["id"])).mappings().one()
        assert dict(stored) == row


def test_create_account_refuses_a_wrong_root_a_used_number_and_an_unknown_parent(books):
    with books.begin() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as caught:
            accounts.create_account(ctx, number="6130", name="X", root="asset", parent="6000",
                                    account_type=None)
        assert (caught.value.code, str(caught.value)) == (
            "account_root_mismatch", "asset is not the root of 6000.")
        with pytest.raises(Refusal) as caught:
            accounts.create_account(ctx, number="6140", name="X", root="bogus", parent="6000",
                                    account_type=None)
        assert (caught.value.code, str(caught.value)) == (
            "account_root_mismatch", "bogus is not the root of 6000.")
        with pytest.raises(Refusal) as caught:
            accounts.create_account(ctx, number="6100", name="X", root="expense", parent="6000",
                                    account_type=None)
        assert (caught.value.code, str(caught.value)) == (
            "account_number_used", "Account number 6100 is already used by Rent.")
        with pytest.raises(Refusal) as caught:
            accounts.create_account(ctx, number="6130", name="X", root="expense", parent="9999",
                                    account_type=None)
        assert (caught.value.code, str(caught.value)) == (
            "no_account", "Account 9999 does not exist in Ground Co.")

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
        assert accounts.find_account(ctx, "6000 Expenses")["number"] == "6000"  # its number and its name


@pytest.mark.parametrize("said", ["6000 Zzz", "Zzz"])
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


def _row(conn, number):
    return conn.execute(select(m.account).where(m.account.c.number == number)).mappings().first()


def test_create_account_refuses_a_duplicate_name_under_the_parent(books):
    """Test 6: a name a live child of the parent holds refuses with the chart's words; another group takes it."""
    with books.begin() as conn:
        ctx = company_ctx(conn)
        for said in ("Rent", "  rent ", "RENT"):
            with pytest.raises(Refusal) as caught:
                accounts.create_account(ctx, number="6120", name=said, root="expense", parent="6000",
                                        account_type=None)
            assert (caught.value.code, str(caught.value)) == (
                "account_exists", f"{said} already exists under 6000 Expenses.")
        assert _row(conn, "6120") is None
        row = accounts.create_account(ctx, number="5300", name="Rent", root="expense", parent="5000",
                                      account_type=None)
        assert (row["name"], _row(conn, "5300")["parent_id"]) == ("Rent", _row(conn, "5000")["id"])


def test_create_account_refuses_a_leaf_or_frozen_parent(books):
    """Test 7: the parent is a group and not frozen."""
    with books.begin() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as caught:
            accounts.create_account(ctx, number="6120", name="Office Rent", root="expense", parent="6100",
                                    account_type=None)
        assert (caught.value.code, str(caught.value)) == (
            "parent_not_group", "6100 Rent is not a group; pick a group.")
        group = accounts.create_account(ctx, number="6500", name="Travel Costs", root="expense", parent="6000",
                                        account_type=None, is_group=True)
        assert (group["is_group"], group["frozen"], group["normal_side"]) == (True, False, "debit")
        conn.execute(m.account.update().where(m.account.c.id == group["id"]).values(frozen=True))
        with pytest.raises(Refusal) as caught:
            accounts.create_account(ctx, number="6510", name="Taxis", root="expense", parent="6500",
                                    account_type=None)
        assert (caught.value.code, str(caught.value)) == ("frozen_account", "6500 Travel Costs is frozen.")
        assert _row(conn, "6120") is None and _row(conn, "6510") is None


def test_create_account_refuses_a_wrong_role(books):
    """Test 8: the role goes through the chart's role check, as a refusal and never as a table error."""
    with books.begin() as conn:
        ctx = company_ctx(conn)
        known = sorted(conn.execute(select(m.account_role.c.name)).scalars())
        with pytest.raises(Refusal) as caught:
            accounts.create_account(ctx, number="6120", name="Misc", root="expense", parent="6000",
                                    account_type="bogus")
        assert (caught.value.code, str(caught.value)) == ("role_unknown", "I can't find a role called 'bogus'.")
        assert caught.value.options == known and "payable" in known
        with pytest.raises(Refusal) as caught:
            accounts.create_account(ctx, number="6120", name="Shelf Stock", root="expense", parent="6000",
                                    account_type="stock")
        assert (caught.value.code, str(caught.value)) == (
            "role_account_mismatch",
            "The inventory role needs an asset, debit-normal account; 6120 Shelf Stock is expense, debit-normal.")
        with pytest.raises(Refusal) as caught:
            accounts.create_account(ctx, number="1600", name="Vehicles", root="asset", parent="1000",
                                    account_type="bank", is_group=True)
        assert (caught.value.code, str(caught.value)) == (
            "group_account", "1600 Vehicles is a group account; only a leaf account holds a role.")
        with pytest.raises(Refusal) as caught:
            accounts.create_account(ctx, number="2110", name="Trade Payables", root="liability", parent="2000",
                                    account_type="payable")
        assert (caught.value.code, str(caught.value)) == (
            "several_payable_accounts",
            "2100 Accounts Payable already holds the accounts payable role, and only one account may hold it.")
        assert all(_row(conn, number) is None for number in ("6120", "1600", "2110"))
        # a role many accounts hold takes a second holder
        row = accounts.create_account(ctx, number="1110", name="Savings", root="asset", parent="1000",
                                      account_type="bank")
        assert (row["account_type"], row["normal_side"]) == ("bank", "debit")


def test_create_account_writes_the_role_side(books):
    """Test 9: a sales returns account is income and debit-normal; the writer writes the role's side."""
    with books.begin() as conn:
        ctx = company_ctx(conn)
        # the books' one live sales returns account is archived first, so the role is free
        conn.execute(m.account.update().where(m.account.c.number == "4130").values(frozen=True))
        row = accounts.create_account(ctx, number="4140", name="Returns and Allowances", root="income",
                                      parent="4000", account_type="sales_returns")
        assert (row["root_type"], row["account_type"], row["normal_side"]) == ("income", "sales_returns", "debit")
        plain = accounts.create_account(ctx, number="4150", name="Other Income", root="income", parent="4000",
                                        account_type=None)
        assert plain["normal_side"] == "credit"
        stated = accounts.create_account(ctx, number="1590", name="Accumulated Wear", root="asset",
                                         parent="1000", account_type=None, normal_side="credit")
        assert stated["normal_side"] == "credit"


def test_a_top_group_name_refuses(books):
    """Test 17: a top group's name is free among the top accounts; a used one refuses with the chart's words."""
    with books.begin() as conn:
        ctx = company_ctx(conn)
        for said in ("Expenses", "expenses"):
            with pytest.raises(Refusal) as caught:
                accounts.create_account(ctx, number="7000", name=said, root="expense", parent=None,
                                        account_type=None, is_group=True)
            assert (caught.value.code, str(caught.value)) == ("account_exists", f"{said} already exists at the top.")
        with pytest.raises(Refusal) as caught:
            accounts.create_account(ctx, number="7000", name="Other", root="bogus", parent=None,
                                    account_type=None, is_group=True)
        assert caught.value.code == "account_root_mismatch"
        assert _row(conn, "7000") is None
        row = accounts.create_account(ctx, number="7000", name="Other Expenses", root="expense", parent=None,
                                      account_type=None, is_group=True)
        assert (row["parent_id"], row["is_group"], row["normal_side"]) == (None, True, "debit")

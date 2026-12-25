"""find_account reads a number with the words of its name, never takes an account by half of what was said, and
offers accounts as "number name"; the account to pay from takes each word letter for letter."""
from __future__ import annotations

import pytest

from erpclaw_core import accounts, payables
from erpclaw_core.common import Refusal, company_ctx

ADDED = [("6110", "Rent of Tools", "expense", "6000", None), ("6220", "Bank Charges", "expense", "6000", None),
         ("6310", "2024 Audit Costs", "expense", "6000", None), ("5010", "Job Materials", "expense", "5000", None),
         ("2150", "401k Payable", "liability", "2000", None),
         ("1190", "Apex Bank", "asset", "1000", "bank"), ("1120", "Savings", "asset", "1000", "bank"),
         ("1130", "Chase Current", "asset", "1000", "bank"), ("1140", "Chase Checking", "asset", "1000", "bank")]


@pytest.fixture
def ctx(engine):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        for number, name, root, parent, role in ADDED:
            accounts.create_account(ctx, number=number, name=name, root=root, parent=parent, account_type=role)
        yield ctx


def _number(ctx, said: str) -> str:
    return accounts.find_account(ctx, said)["number"]


@pytest.mark.parametrize("said, number", [
    ("6100", "6100"), ("Rent", "6100"), ("6100 Rent", "6100"), ("Rent (6100)", "6100"), ("6100 - Rent", "6100"),
    ("rent 6100", "6100"), ("5010 Job Materials", "5010"), ("5010 Materials", "5010"), ("Bank charge", "6220"),
    ("Bank", "1100"), ("401k payable", "2150"), ("2150 401k payable", "2150"), ("2024 Audit Costs", "6310"),
    ("6310 2024 Audit Costs", "6310"), ("Rents", "6100"), ("6110 Rent", "6110"), ("6110: RENT OF TOOLS", "6110")])
def test_a_number_with_its_own_words_finds_the_account(ctx, said, number):
    assert _number(ctx, said) == number


@pytest.mark.parametrize("said, text", [
    ("6100 Bank", "6100 is Rent, and Bank is 1100. Which one?"),
    ("1100 Rent", "1100 is Bank, and Rent is 6100. Which one?"),
    ("6100 Rent of Tools", "6100 is Rent, and Rent of Tools is 6110. Which one?"),
    ("6100 Banc", "6100 is Rent, and Bank is 1100, Apex Bank is 1190, Bank Charges is 6220. Which one?")])
def test_the_number_of_one_account_with_the_name_of_another_is_a_question(ctx, said, text):
    with pytest.raises(Refusal) as caught:
        accounts.find_account(ctx, said)
    assert (caught.value.code, caught.value.message) == ("account_ambiguous", text)
    assert caught.value.data["field"] == "account"
    for label in caught.value.options:  # the choices go back as they are
        assert f"{_number(ctx, label)} " in f"{label} "


@pytest.mark.parametrize("backwards", [False, True])
def test_the_accounts_of_a_question_come_in_one_order_whatever_order_the_books_give(ctx, monkeypatch, backwards):
    rows = accounts._company_accounts(ctx)
    rows = rows[::-1] if backwards else rows
    monkeypatch.setattr(accounts, "_company_accounts", lambda _ctx: list(rows))
    with pytest.raises(Refusal) as caught:
        accounts.find_account(ctx, "6100 Banc")
    assert caught.value.message == "6100 is Rent, and Bank is 1100, Apex Bank is 1190, Bank Charges is 6220. Which one?"


@pytest.mark.parametrize("said", ["9999 Rent", "6100 Repairs", "Repairs"])
def test_what_is_no_account_is_not_found_by_half_of_it(ctx, said):
    with pytest.raises(Refusal) as caught:
        accounts.find_account(ctx, said)
    assert caught.value.code == "account_unknown"


def test_every_form_of_each_account_finds_it_and_no_number_takes_another_name(ctx):
    for number, name, *_ in ADDED:
        for said in (number, name, f"{number} {name}", f"{name} ({number})", f"{number} - {name}",
                     f"{number}: {name.upper()}"):
            assert _number(ctx, said) == number, said
    for number, name, *_ in ADDED[:5]:
        for other, other_name, *_ in ADDED[:5]:
            if other == number or set(other_name.casefold().split()) <= set(name.casefold().split()):
                continue
            with pytest.raises(Refusal):
                accounts.find_account(ctx, f"{number} {other_name}")


def test_the_choices_are_number_and_name_with_the_accounts_that_take_postings_first(ctx):
    with pytest.raises(Refusal) as caught:
        accounts.find_account(ctx, "Zzz")
    labels = caught.value.options
    assert "6100 Rent" in labels and labels[0] == "1100 Bank"
    assert labels.index("6900 Rounding") < labels.index("1000 Assets")  # a group comes after the leaves
    assert [choice["ref"] for choice in caught.value.data["choices"]] == labels
    assert all(_number(ctx, label) == label.split(" ", 1)[0] for label in labels)


@pytest.mark.parametrize("said, number", [("Bank", "1100"), ("1190", "1190"), ("my savings", "1120"),
                                          ("Apex", "1190"), ("Savings", "1120")])
def test_the_account_to_pay_from_takes_each_word_letter_for_letter(ctx, said, number):
    assert payables.paying_account(ctx, said)["number"] == number


def test_a_word_that_is_only_like_a_name_is_a_question_when_paying(ctx):
    for said, shown in (("Amex", ["1190 Apex Bank"]), ("Amex Bank", ["1190 Apex Bank"]),
                        ("Chase", ["1130 Chase Current", "1140 Chase Checking"])):
        with pytest.raises(Refusal) as caught:
            payables.paying_account(ctx, said)
        assert (caught.value.code, caught.value.options) == ("account_ambiguous", shown), said


@pytest.mark.parametrize("said", ["my savngs", "Savngs"])
def test_a_misspelled_word_to_pay_from_is_a_question_and_no_landing(ctx, said):
    with pytest.raises(Refusal) as caught:
        payables.paying_account(ctx, said)
    assert (caught.value.code, caught.value.options) == ("account_ambiguous", ["1120 Savings"]), said


def test_a_word_fit_to_pay_from_carries_its_note(ctx):
    found = payables.paying_account(ctx, "my savings")
    assert found["Read_as"] == "'my savings' was read as 1120 Savings."

"""The shared preview shapes and the bank-or-clearing check; no database."""
import pytest

from erpclaw_core.common import Refusal
from erpclaw_core.previews import (BANK_OR_CLEARING, CardRow, PostingLine, PreviewBase,
                                   require_bank_or_clearing)


def account(**over):
    row = {"number": "1200", "name": "Bank current", "is_group": False, "account_type": "bank",
           "frozen": False}
    row.update(over)
    return row


def test_posting_line_gives_back_its_values():
    line = PostingLine(account_number="1200", account_name="Bank current", debit="100.00", credit="0",
                       party="Acme Ltd")
    assert line.model_dump() == {"account_number": "1200", "account_name": "Bank current",
                                 "debit": "100.00", "credit": "0", "party": "Acme Ltd"}


def test_posting_line_party_is_empty_when_not_given():
    line = PostingLine(account_number="4000", account_name="Sales", debit="0", credit="100.00")
    assert line.party == ""


def test_card_row_gives_back_its_label_and_value():
    row = CardRow(label="Amount", value="100.00 EUR")
    assert (row.label, row.value) == ("Amount", "100.00 EUR")


def test_preview_base_is_empty_by_default():
    preview = PreviewBase()
    assert (preview.lines, preview.read_set, preview.card_rows) == ([], [], [])


def test_preview_base_builds_from_plain_values():
    preview = PreviewBase(
        lines=[{"account_number": "1200", "account_name": "Bank current", "debit": "100.00", "credit": "0"},
               {"account_number": "4000", "account_name": "Sales", "debit": "0", "credit": "100.00",
                "party": "Acme Ltd"}],
        read_set=[("account", "a-1"), ("party", "p-1")],
        card_rows=[{"label": "Amount", "value": "100.00 EUR"}])
    assert preview.lines == [
        PostingLine(account_number="1200", account_name="Bank current", debit="100.00", credit="0"),
        PostingLine(account_number="4000", account_name="Sales", debit="0", credit="100.00", party="Acme Ltd")]
    assert preview.read_set == [("account", "a-1"), ("party", "p-1")]
    assert preview.card_rows == [CardRow(label="Amount", value="100.00 EUR")]


def test_default_lists_are_not_shared_between_previews():
    first = PreviewBase(read_set=[("account", "a-1")])
    second = PreviewBase()
    assert second.read_set == []
    assert first.read_set == [("account", "a-1")]


def test_a_preview_output_keeps_its_own_fields_beside_the_base():
    class PreviewPaymentOut(PreviewBase):
        amount: str
        currency: str = "EUR"

    out = PreviewPaymentOut(amount="100.00",
                            lines=[PostingLine(account_number="1200", account_name="Bank current",
                                               debit="0", credit="100.00")],
                            read_set=[("account", "a-1")],
                            card_rows=[CardRow(label="Pay", value="100.00 EUR")])
    assert isinstance(out, PreviewBase)
    assert (out.amount, out.currency) == ("100.00", "EUR")
    assert out.lines[0].credit == "100.00"
    assert out.read_set == [("account", "a-1")]
    assert out.card_rows == [CardRow(label="Pay", value="100.00 EUR")]
    assert set(out.model_dump()) == {"amount", "currency", "lines", "read_set", "card_rows"}


def test_bank_or_clearing_kinds():
    assert BANK_OR_CLEARING == ("bank", "provider_clearing")


@pytest.mark.parametrize("kind", ["bank", "provider_clearing"])
def test_a_bank_or_clearing_leaf_passes(kind):
    assert require_bank_or_clearing(account(account_type=kind)) is None


@pytest.mark.parametrize("over", [{"account_type": "receivable"}, {"account_type": None},
                                  {"is_group": True}, {"is_group": True, "frozen": True},
                                  {"account_type": "expense", "frozen": True}])
def test_a_group_or_another_kind_is_not_a_bank(over):
    with pytest.raises(Refusal) as refused:
        require_bank_or_clearing(account(number="1100", name="Debtors", **over))
    assert refused.value.code == "account_not_bank"
    assert refused.value.message == "1100 Debtors is not a bank or clearing account."


@pytest.mark.parametrize("kind", ["bank", "provider_clearing"])
def test_a_frozen_bank_or_clearing_leaf_is_refused_as_frozen(kind):
    with pytest.raises(Refusal) as refused:
        require_bank_or_clearing(account(account_type=kind, frozen=True))
    assert refused.value.code == "account_frozen"
    assert refused.value.message == "1200 Bank current is frozen."

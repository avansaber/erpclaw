"""The sentence on what 1910 is made of names only the parts that are not zero."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

import erpclaw_core.contracts as contracts
from erpclaw_move_in import verify
from erpclaw_move_in.verify import Ahead, Proof
from movein_flow import move_books, verify as read_verify
from test_verify_edges import record_masters_and_bills

assert move_books is not None  # the shared books fixture


@pytest.fixture
def open_names(monkeypatch):
    monkeypatch.setattr(contracts, "AMOUNT_WHAT", contracts.AMOUNT_WHAT + verify.CONTRACT.amounts)


def _proof(invoices: str, stock: str, bills: str) -> Proof:
    """A proof with a list of balances that ties, whose 1910 holds exactly what the three parts make."""
    clearing = -(Decimal(invoices) + Decimal(stock) - Decimal(bills))
    return Proof(
        start=date(2026, 1, 1), batches=3, source_debit=Decimal("100.00"), source_credit=Decimal("100.00"),
        books_debit=Decimal("100.00"), books_credit=Decimal("100.00"), clearing=clearing,
        clearing_number="1910", clearing_name="Temporary Opening",
        open_invoices=Decimal(invoices), receivables=Decimal(invoices),
        open_bills=Decimal(bills), payables=Decimal(bills),
        stock_source=Decimal(stock), stock_books=Decimal(stock), rows=[], matches=True, failures=[],
        ahead=Ahead([], {}, True))


MIXES = [
    ("12.50", "0.00", "0.00", "That is open invoices of 12.50."),
    ("0.00", "7.25", "0.00", "That is stock of 7.25."),
    ("0.00", "0.00", "3.10", "That is open bills of 3.10."),
    ("12.50", "7.25", "0.00", "That is open invoices of 12.50 plus stock of 7.25."),
    ("12.50", "0.00", "3.10", "That is open invoices of 12.50 less open bills of 3.10."),
    ("0.00", "7.25", "3.10", "That is stock of 7.25 less open bills of 3.10."),
    ("12.50", "7.25", "3.10", "That is open invoices of 12.50 plus stock of 7.25 less open bills of 3.10."),
]


@pytest.mark.parametrize("invoices,stock,bills,said", MIXES)
def test_each_mix_of_parts_says_only_the_parts_that_are_not_zero(open_names, invoices, stock, bills, said):
    proof = _proof(invoices, stock, bills)
    result = verify.render_proof(proof, "USD")
    # The parts add up to what 1910 holds: the sum is in the test, not in the code under test.
    assert Decimal(invoices) + Decimal(stock) - Decimal(bills) == -proof.clearing
    assert said in result.text
    assert result.text.count("That is") == 1
    verdict = result.text.split(" The source file totals")[0]
    for zero_part in ("open invoices of 0.00", "stock of 0.00", "open bills of 0.00"):
        assert zero_part not in verdict
    # check_answer holds the amounts to the order of the text, and the record holds the parts of the sentence only.
    shown = contracts.check_answer(verify.CONTRACT, result)
    parts = [(a["what"], a["value"]) for a in shown
             if a["what"] in ("open_invoices", "stock_books", "open_bills")][:3]
    named = {"open_invoices": invoices, "stock_books": stock, "open_bills": bills}
    sentence = [(k, v) for k, v in named.items() if Decimal(v) != 0]
    assert parts[:len(sentence)] == sentence


def test_with_no_part_there_is_no_sentence_on_what_1910_is_made_of(open_names):
    proof = _proof("0.00", "0.00", "0.00")
    result = verify.render_proof(proof, "USD")
    assert "That is" not in result.text
    assert result.text.startswith("Everything matches. 1910 Temporary Opening holds 0.00, and the sign-off clears it.")
    contracts.check_answer(verify.CONTRACT, result)


def test_only_open_bills_through_the_door_say_open_bills_of_the_total(move_books):
    eng, owner = move_books
    record_masters_and_bills(eng, owner)
    read = read_verify(eng, owner)
    assert read["data"]["clearing"] == "1080.75"
    assert "1910 Temporary Opening holds 1,080.75 debit, and the sign-off clears it. " \
           "That is open bills of 1,080.75. " in read["text"]
    assert "plus stock of 0.00" not in read["text"] and "open invoices of 0.00" not in read["text"]
    assert [a["what"] for a in read["amounts"][:2]] == ["clearing", "open_bills"]

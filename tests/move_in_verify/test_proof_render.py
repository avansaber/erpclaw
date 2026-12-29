"""The proof's answer and the sign-off's shapes, without books."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

import erpclaw_core.contracts as contracts
from erpclaw_move_in import sign_off, verify
from erpclaw_move_in.verify import Proof, ProofRow


@pytest.fixture
def open_names(monkeypatch):
    """The proof's amount names, added to the core list for these tests."""
    monkeypatch.setattr(contracts, "AMOUNT_WHAT",
                        contracts.AMOUNT_WHAT + verify.CONTRACT.amounts)


def row(number: str, name: str, source: str, books: str, diff: str) -> ProofRow:
    return ProofRow(f"id-{number}", number, name, Decimal(source), Decimal(books), Decimal(diff))


def before_proof() -> Proof:
    return Proof(
        start=date(2026, 1, 1), batches=7, source_debit=Decimal("23950.50"),
        source_credit=Decimal("23950.50"), books_debit=Decimal("23950.50"),
        books_credit=Decimal("23950.50"), clearing=Decimal("-2869.75"),
        clearing_number="1910", clearing_name="Temporary Opening",
        open_invoices=Decimal("2450.50"), receivables=Decimal("2450.50"),
        open_bills=Decimal("1080.75"), payables=Decimal("1080.75"),
        stock_source=Decimal("1500.00"), stock_books=Decimal("1500.00"),
        rows=[row("1100", "Bank", "20000.00", "20000.00", "0.00"),
              row("1200", "Accounts Receivable", "2450.50", "2450.50", "0.00"),
              row("1300", "Inventory", "1500.00", "1500.00", "0.00"),
              row("2100", "Accounts Payable", "-1080.75", "-1080.75", "0.00"),
              row("3900", "Opening Balance Equity", "-22869.75", "-20000.00", "2869.75")],
        matches=False, failures=["clearing", "account:3900"],
        source_net_debit=Decimal("23950.50"), source_net_credit=Decimal("23950.50"),
        equity_number="3900", equity_name="Opening Balance Equity")


def test_proof_answer_before_sign_off(open_names):
    result = verify.render_proof(before_proof(), "USD")
    assert result.data == {
        "batches": 7, "source_debit": "23950.50", "source_credit": "23950.50",
        "books_debit": "23950.50", "books_credit": "23950.50", "clearing": "-2869.75",
        "open_invoices": "2450.50", "receivables": "2450.50", "open_bills": "1080.75",
        "payables": "1080.75", "stock_source": "1500.00", "stock_books": "1500.00",
        "source_net_debit": "23950.50", "source_net_credit": "23950.50", "equity_by_hand": "0.00",
        "undone_invoices": "0.00", "undone_bills": "0.00", "matches": False, "ready": False,
        "accounts": [
            {"account": "1100", "source": "20000.00", "books": "20000.00", "diff": "0.00"},
            {"account": "1200", "source": "2450.50", "books": "2450.50", "diff": "0.00"},
            {"account": "1300", "source": "1500.00", "books": "1500.00", "diff": "0.00"},
            {"account": "2100", "source": "-1080.75", "books": "-1080.75", "diff": "0.00"},
            {"account": "3900", "source": "-22869.75", "books": "-20000.00",
             "diff": "2869.75"}]}
    assert result.text == (
        "1910 Temporary Opening is not at zero. "
        "3900 Opening Balance Equity differs from the source. "
        "The source file totals 23,950.50 debit and 23,950.50 credit; "
        "the books total 23,950.50 debit and 23,950.50 credit. "
        "With the sales and costs of the file in 3900, the file totals 23,950.50 debit and 23,950.50 credit. "
        "1910 Temporary Opening is at -2,869.75. "
        "Open invoices total 2,450.50 against receivables of 2,450.50; "
        "open bills total 1,080.75 against payables of 1,080.75. "
        "The stock rows total 1,500.00 against stock of 1,500.00. "
        "1100 Bank: source 20,000.00, books 20,000.00. "
        "1200 Accounts Receivable: source 2,450.50, books 2,450.50. "
        "1300 Inventory: source 1,500.00, books 1,500.00. "
        "2100 Accounts Payable: source -1,080.75, books -1,080.75. "
        "3900 Opening Balance Equity: source -22,869.75, books -20,000.00. "
        "This counts the entries of the move only: opening, opening stock, old open items "
        "and sign-off. Other entries do not change it.")
    assert contracts.check_answer(verify.CONTRACT, result) == [
        {"what": "source_debit", "of": None, "value": "23950.50", "currency": "USD"},
        {"what": "source_credit", "of": None, "value": "23950.50", "currency": "USD"},
        {"what": "books_debit", "of": None, "value": "23950.50", "currency": "USD"},
        {"what": "books_credit", "of": None, "value": "23950.50", "currency": "USD"},
        {"what": "source_net_debit", "of": None, "value": "23950.50", "currency": "USD"},
        {"what": "source_net_credit", "of": None, "value": "23950.50", "currency": "USD"},
        {"what": "clearing", "of": "1910", "value": "-2869.75", "currency": "USD"},
        {"what": "open_invoices", "of": None, "value": "2450.50", "currency": "USD"},
        {"what": "receivables", "of": None, "value": "2450.50", "currency": "USD"},
        {"what": "open_bills", "of": None, "value": "1080.75", "currency": "USD"},
        {"what": "payables", "of": None, "value": "1080.75", "currency": "USD"},
        {"what": "stock_source", "of": None, "value": "1500.00", "currency": "USD"},
        {"what": "stock_books", "of": None, "value": "1500.00", "currency": "USD"},
        {"what": "source", "of": "1100", "value": "20000.00", "currency": "USD"},
        {"what": "books", "of": "1100", "value": "20000.00", "currency": "USD"},
        {"what": "source", "of": "1200", "value": "2450.50", "currency": "USD"},
        {"what": "books", "of": "1200", "value": "2450.50", "currency": "USD"},
        {"what": "source", "of": "1300", "value": "1500.00", "currency": "USD"},
        {"what": "books", "of": "1300", "value": "1500.00", "currency": "USD"},
        {"what": "source", "of": "2100", "value": "-1080.75", "currency": "USD"},
        {"what": "books", "of": "2100", "value": "-1080.75", "currency": "USD"},
        {"what": "source", "of": "3900", "value": "-22869.75", "currency": "USD"},
        {"what": "books", "of": "3900", "value": "-20000.00", "currency": "USD"}]


def test_proof_answer_after_sign_off(open_names):
    proof = before_proof()
    proof.clearing = Decimal("0.00")
    proof.rows[-1] = row("3900", "Opening Balance Equity", "-22869.75", "-22869.75", "0.00")
    proof.matches = True
    proof.failures = []
    result = verify.render_proof(proof, "USD")
    assert result.data["clearing"] == "0.00"
    assert result.data["matches"] is True
    assert result.text.startswith(
        "The balance of each account equals the source's, the open items equal the receivable "
        "and the payable, the stock equals the stock rows, and 1910 Temporary Opening is at 0.00.")
    assert result.text.endswith("This counts the entries of the move only: opening, opening stock, old open items "
        "and sign-off. Other entries do not change it.")
    contracts.check_answer(verify.CONTRACT, result)


def test_proof_answer_without_balances_leaves_nulls_out(open_names):
    proof = Proof(
        start=date(2026, 1, 1), batches=2, source_debit=None, source_credit=None,
        books_debit=Decimal("2450.50"), books_credit=Decimal("2450.50"),
        clearing=Decimal("-2450.50"), clearing_number="1910",
        clearing_name="Temporary Opening", open_invoices=Decimal("2450.50"),
        receivables=Decimal("2450.50"), open_bills=Decimal("0.00"), payables=Decimal("0.00"),
        stock_source=None, stock_books=Decimal("0.00"), rows=[],
        matches=False, failures=["clearing"])
    result = verify.render_proof(proof, "USD")
    assert result.data["source_debit"] is None
    assert result.data["stock_source"] is None
    assert result.data["accounts"] == []
    whats = [entry.what for entry in result.amounts]
    assert whats == ["books_debit", "books_credit", "clearing", "open_invoices", "receivables",
                     "open_bills", "payables", "stock_books"]
    assert result.text.startswith(
        "The list of all balances from the old books is not in yet, so the move cannot be compared as a whole. "
        "import_movein_balances brings it in. 1910 Temporary Opening is not at zero. "
        "The books total 2,450.50 debit and 2,450.50 credit. ")
    assert "with no balances file to compare" not in result.text
    contracts.check_answer(verify.CONTRACT, result)


def _plan(clearing: str) -> sign_off.Plan:
    return sign_off.Plan(
        start=date(2026, 1, 1), clearing=Decimal(clearing),
        clearing_account={"id": "clearing-id", "number": "1910", "name": "Temporary Opening"},
        equity_account={"id": "equity-id", "number": "3900",
                        "name": "Opening Balance Equity"},
        batches=[], preview=None)


class FakeCtx:
    currency = "USD"


def test_journal_input_for_a_credit_clearing():
    assert sign_off._journal_input(FakeCtx(), _plan("-2869.75")) == {
        "date": "2026-01-01",
        "memo": "Move-in sign-off: 1910 Temporary Opening into 3900 Opening Balance Equity",
        "lines": [
            {"account_id": "clearing-id",
             "debit": {"value": "2869.75", "currency": "USD"}, "credit": None},
            {"account_id": "equity-id", "debit": None,
             "credit": {"value": "2869.75", "currency": "USD"}}]}


def test_journal_input_for_a_debit_clearing():
    made = sign_off._journal_input(FakeCtx(), _plan("1080.75"))
    assert made["lines"] == [
        {"account_id": "clearing-id", "debit": None,
         "credit": {"value": "1080.75", "currency": "USD"}},
        {"account_id": "equity-id",
         "debit": {"value": "1080.75", "currency": "USD"}, "credit": None}]


def test_result_texts():
    clearing = {"number": "1910", "name": "Temporary Opening"}
    equity = {"number": "3900", "name": "Opening Balance Equity"}
    done = sign_off._result(FakeCtx(), clearing, equity, "JE-2026-00001", "-2869.75")
    assert done.text == ("Signed off the move: JE-2026-00001 moved 2,869.75 USD from "
                         "1910 Temporary Opening into 3900 Opening Balance Equity.")
    assert done.data == {"number": "JE-2026-00001", "moved": "-2869.75"}
    assert done.amounts == []
    nothing = sign_off._result(FakeCtx(), clearing, equity, None, "0.00")
    assert nothing.data == {"number": None, "moved": "0.00"}


def test_preview_lines_are_the_journal_preview_s_own():
    plan = _plan("-2869.75")
    plan.preview = {"lines": [
        {"account_number": "1910", "account_name": "Temporary Opening",
         "debit": "2869.75", "credit": "0", "party": ""},
        {"account_number": "3900", "account_name": "Opening Balance Equity",
         "debit": "0", "credit": "2869.75", "party": ""}]}
    assert sign_off._preview_lines(plan) == plan.preview["lines"]

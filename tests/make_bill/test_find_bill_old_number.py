"""A bill is found by its number, then by the number it had in earlier books, then by the last digits. Two bills that fit
the same step come back as a question with both as choices, each shown with its old number. A supplier payment does
the same for the bills it names."""
from __future__ import annotations

import pytest

from erpclaw_core import approvals
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY
from erpclaw_purchases import submit
from tests.make_bill.test_made_bills import INITECH, PIED, _ids, _make, _opening, books  # noqa: F401


@pytest.fixture
def numbers(books):
    """Four bills brought in: two of Initech with 1042 at the end of their old numbers, one of Initech and one
    of Pied Piper with the same old number QB-1042, and one with a different old number."""
    def old(supplier, number):
        return _opening(books, supplier, "50.00", {"original_date": "2025-12-15", "old_number": number})
    made = _make(books, old(INITECH, "QB-1042"), old(INITECH, "QB-2210"), old(PIED, "QB-1042"),
                 old(INITECH, "ZZ-1042"))
    return books, [row["number"] for row in made]


def _find(engine, said):
    with engine.connect() as conn:
        return submit.find_bill(company_ctx(conn), said, ("submitted",))


def _refusal(engine, said) -> Refusal:
    with pytest.raises(Refusal) as caught:
        _find(engine, said)
    return caught.value


def test_a_bill_is_found_by_its_number(numbers):
    engine, (first, second, third, fourth) = numbers
    assert _find(engine, second.lower())["number"] == second


def test_a_bill_is_found_by_its_old_number(numbers):
    engine, (first, second, third, fourth) = numbers
    assert _find(engine, "qb-2210")["number"] == second


def test_a_bill_is_found_by_the_last_digits_of_its_old_number(numbers):
    engine, (first, second, third, fourth) = numbers
    assert _find(engine, "2210")["number"] == second


def test_two_bills_with_one_old_number_come_back_as_a_question(numbers):
    engine, (first, second, third, fourth) = numbers
    refusal = _refusal(engine, "QB-1042")
    assert refusal.code == "bill_unknown" and refusal.data["field"] == "bill"
    assert [c["ref"] for c in refusal.data["choices"]] == [third, first]
    assert f"{first} (old QB-1042, {INITECH}" in refusal.message
    assert f"{third} (old QB-1042, {PIED}" in refusal.message


def test_the_last_digits_of_three_bills_come_back_as_a_question(numbers):
    engine, (first, second, third, fourth) = numbers
    refusal = _refusal(engine, "1042")
    assert refusal.code == "bill_unknown"
    assert sorted(c["ref"] for c in refusal.data["choices"]) == sorted([first, third, fourth])


def _pay(*bills):
    return {"supplier": INITECH, "amount": "50.00", "date": "2026-10-26", "bills": list(bills)}


def test_a_supplier_payment_finds_a_bill_by_the_last_digits_and_shows_its_old_number(numbers):
    engine, (first, second, third, fourth) = numbers
    card = approvals.propose(engine, REGISTRY.contracts["pay_supplier"], _pay("2210"))
    assert card.status == "card", card.text
    assert (f"Applied to {second} (old number QB-2210)", "50.00 of 50.00 owed; 0.00 remains") in [
        tuple(line) for line in card.card["lines"]]


def test_a_supplier_payment_asks_with_choices_when_the_last_digits_fit_two_bills(numbers):
    engine, (first, second, third, fourth) = numbers
    with pytest.raises(Refusal) as caught:
        approvals.propose(engine, REGISTRY.contracts["pay_supplier"], _pay("1042"))
    refusal = caught.value
    assert refusal.code == "bill_ambiguous"
    assert sorted(c["ref"]["bills"][0] for c in refusal.data["choices"]) == sorted([first, fourth])
    assert any("QB-1042" in c["label"] for c in refusal.data["choices"])
    # a choice sent back is accepted
    chosen = next(c for c in refusal.data["choices"] if "QB-1042" in c["label"])
    card = approvals.propose(engine, REGISTRY.contracts["pay_supplier"], _pay(*chosen["ref"]["bills"]))
    assert card.status == "card", card.text


def test_an_empty_number_names_no_bill(numbers):
    engine, _ = numbers
    _make(engine, {"supplier_id": _ids(engine)[INITECH], "bill_date": "2026-10-16",
                   "lines": [{"account_id": _ids(engine)["6200"], "amount": "20.00"}]})
    for said in ("", "   "):
        refusal = _refusal(engine, said)
        assert refusal.code == "bill_unknown" and "I can't find bill" in refusal.message

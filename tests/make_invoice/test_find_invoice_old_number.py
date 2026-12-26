"""A payment finds an invoice by its number, then by the number it had in earlier books, then by the last digits. Two
invoices that fit the same step come back as a question with both as choices, each shown with its old number. The
card of the payment shows the old number too."""
from __future__ import annotations

import pytest

from erpclaw_core import door
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_sales import service

from make_books import Books, books, play  # noqa: F401  (books: the fixture)
from test_make_invoice import ready  # noqa: F401


def _opening(ready, customer, old, amount="100.00"):
    return {"customer_id": ready.ids[customer], "lines": [{"amount": amount}],
            "opening": {"original_date": "2025-12-18", "old_number": old}}


@pytest.fixture
def invoices(ready: Books):
    """Four opening invoices with the old numbers QB-1042, HX-1042 (Hooli's), QB-2210 and ZZ-1042."""
    _, out = ready.make([_opening(ready, "Acme Corporation", "QB-1042"), _opening(ready, "Hooli", "HX-1042"),
                         _opening(ready, "Acme Corporation", "QB-2210"), _opening(ready, "Acme Corporation", "ZZ-1042")])
    assert out.status == "committed", out.text
    return ready, out.data["numbers"]


def _pay(ready, said):
    return door.act(ready.engine, "record_payment", {"invoice": said, "amount": "10.00"}, ready.owner)


def test_an_invoice_is_found_by_its_number(invoices):
    ready, (first, second, third, fourth) = invoices
    card = _pay(ready, third.lower())
    assert card["kind"] == "card", card
    assert f"{third} (old number QB-2210)" in str(card), card


def test_an_invoice_is_found_by_its_old_number_and_the_card_shows_it(invoices):
    ready, (first, second, third, fourth) = invoices
    card = _pay(ready, "qb-2210")
    assert card["kind"] == "card", card
    assert f"{third} (old number QB-2210)" in str(card), card


def test_an_invoice_is_found_by_the_last_digits_of_its_old_number(invoices):
    ready, (first, second, third, fourth) = invoices
    card = _pay(ready, "2210")
    assert card["kind"] == "card", card
    assert f"{third} (old number QB-2210)" in str(card), card


def test_two_invoices_that_fit_come_back_as_a_question_with_both_as_choices(invoices):
    ready, (first, second, third, fourth) = invoices
    refused = _pay(ready, "1042")
    assert refused["kind"] == "refusal" and refused["code"] == "invoice_unknown", refused
    assert "More than one invoice" in refused["text"], refused
    assert {first, second, fourth} <= {c["fields"]["invoice"] for c in refused["choices"]}
    assert any("old QB-1042" in c["label"] for c in refused["choices"]), refused
    # a choice sent back is accepted
    chosen = next(c for c in refused["choices"] if "old QB-1042" in c["label"])
    card = door.act(ready.engine, "record_payment", {**chosen["fields"], "amount": "10.00"}, ready.owner)
    assert card["kind"] == "card", card


def test_the_choices_are_the_invoices_that_fit_and_no_other(invoices):
    ready, (first, second, third, fourth) = invoices
    refused = _pay(ready, "1042")
    assert sorted(c["fields"]["invoice"] for c in refused["choices"]) == sorted([first, second, fourth])


def test_an_empty_number_names_no_invoice(invoices):
    ready, (first, second, third, fourth) = invoices
    _, out = ready.make([{"customer_id": ready.ids["Acme Corporation"], "lines": [{"account_id": ready.ids["4200 Consulting"], "amount": "20.00"}]}])
    assert out.status == "committed", out.text
    for said in ("", "   "):
        with ready.engine.connect() as conn:
            with pytest.raises(Refusal) as caught:
                service.find_invoice(company_ctx(conn), said)
        assert caught.value.code == "invoice_unknown" and "can't find invoice" in caught.value.message


def test_a_cancelled_invoice_does_not_hold_its_old_number_against_the_live_one(ready: Books):
    """The right invoice made under the old number of a cancelled one is the one found by that number."""
    _, out = ready.make([_opening(ready, "Acme Corporation", "QB-77", "120.00")])
    assert out.status == "committed", out.text
    first = out.data["numbers"][0]
    play(ready.engine, ready.owner, "cancel_invoice", {"invoice": first})
    _, out = ready.make([_opening(ready, "Acme Corporation", "QB-77", "110.00")])
    assert out.status == "committed", out.text
    second = out.data["numbers"][0]
    with ready.engine.connect() as conn:
        found = service.find_invoice(company_ctx(conn), "qb-77")
    assert found["number"] == second

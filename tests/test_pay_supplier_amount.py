"""pay_supplier: a warning when the money pays less than one tenth of what is open on the bills it pays, and a
question when no amount was said.

Through door.act and door.approve on made-up books with the test mark, so the card's amounts are checked against
its strings, and the card made again after the Yes must equal the shown one. Every figure is this file's own.
"""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

SUPPLIER = "Quarry Stone Works"
TODAY = "2026-11-15"


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Harbor Dental Supply", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"})
        _play(eng, owner, "add_supplier", {"name": SUPPLIER})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _bill(eng, owner, amount, day, **fields) -> str:
    posted = _play(eng, owner, "record_bill", {"supplier": SUPPLIER, "date": day, **fields,
                                               "lines": [{"account": "6300", "amount": amount}]})
    return posted["data"]["number"]


def _small(card) -> list[str]:
    return [w for w in card["warnings"] if "that is open on" in w]


def test_one_unit_of_a_large_bill_warns_and_posts(books):
    eng, owner = books
    number = _bill(eng, owner, "4000.00", "2026-11-02")
    card = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "amount": "1.00", "pay_from": "1100"}, owner)
    assert card["kind"] == "card", card
    assert _small(card) == [f"This pays 1.00 of the 4,000.00 that is open on {number}. 3,999.00 stays open."]
    # the card is made again from the request after the Yes; the warning comes from the plan, so both are equal
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"


def test_a_real_part_payment_and_a_payment_over_two_bills(books):
    eng, owner = books
    _bill(eng, owner, "10.00", "2026-11-02")
    _bill(eng, owner, "5000.00", "2026-11-03")
    card = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "amount": "600.00", "pay_from": "1100"}, owner)
    assert card["kind"] == "card", card
    assert _small(card) == []
    card = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "amount": "20.00", "pay_from": "1100"}, owner)
    assert card["kind"] == "card", card
    assert _small(card) == ["This pays 20.00 of the 5,010.00 that is open on 2 bills. 4,990.00 stays open."]


def test_no_amount_with_one_open_bill_asks_and_offers_all_of_it(books):
    eng, owner = books
    number = _bill(eng, owner, "4000.00", "2026-11-02")
    refused = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "pay_from": "1100"}, owner)
    assert (refused["kind"], refused["code"], refused["field"]) == ("refusal", "amount_missing", "amount"), refused
    assert refused["text"] == f"How much was paid to {SUPPLIER}? {number} is open with 4,000.00 USD."
    assert refused["choices"] == [{"label": "All of it: 4,000.00 USD",
                                   "fields": {"amount": "4000.00", "bills": [number]}}]
    card = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "pay_from": "1100",
                                          **refused["choices"][0]["fields"]}, owner)
    assert card["kind"] == "card", card
    assert _small(card) == []


def test_no_amount_with_three_open_bills_names_the_oldest_and_the_sum(books):
    eng, owner = books
    first = _bill(eng, owner, "600.00", "2026-11-02")
    _bill(eng, owner, "1500.00", "2026-11-03")
    _bill(eng, owner, "2700.00", "2026-11-04")
    refused = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "pay_from": "1100"}, owner)
    assert (refused["kind"], refused["code"], refused["field"]) == ("refusal", "amount_missing", "amount"), refused
    assert refused["text"] == (f"How much was paid to {SUPPLIER}? 3 bills are open, 4,800.00 USD in all. "
                               f"The oldest is {first} with 600.00.")
    assert refused["choices"] == [
        {"label": f"The oldest: {first}, 600.00 USD", "fields": {"amount": "600.00", "bills": [first]}},
        {"label": "All of it: 4,800.00 USD", "fields": {"amount": "4800.00"}}]
    for choice in refused["choices"]:
        card = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "pay_from": "1100", **choice["fields"]}, owner)
        assert card["kind"] == "card", card


def test_no_amount_and_no_open_bill_says_nothing_is_owed(books):
    eng, owner = books
    refused = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "pay_from": "1100"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "nothing_owed"), refused
    assert refused["text"] == f"You don't owe {SUPPLIER} anything in these books."
    assert refused["choices"] == []


def test_no_amount_with_every_bill_on_hold_refuses_at_once(books):
    eng, owner = books
    number = _bill(eng, owner, "800.00", "2026-11-02")
    _play(eng, owner, "hold_bill", {"bill": number})
    refused = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "pay_from": "1100"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "bills_on_hold"), refused
    assert refused["text"] == f"Every open bill of {SUPPLIER} is on hold: {number}. Release one first."
    # the same words as a payment with an amount gets
    paid = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "pay_from": "1100", "amount": "80.00"}, owner)
    assert (paid["code"], paid["text"]) == (refused["code"], refused["text"])


def test_no_amount_with_every_bill_dated_later_refuses_at_once(books):
    eng, owner = books
    _bill(eng, owner, "800.00", "2026-11-10")
    refused = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "pay_from": "1100", "date": "2026-11-05"},
                       owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "owed_after_payment"), refused
    assert refused["text"] == (f"{SUPPLIER}'s deliveries are all dated after 2026-11-05, the payment's date, so this "
                               "payment can't settle them.")


def test_no_amount_on_a_future_day_refuses_at_once(books):
    eng, owner = books
    _bill(eng, owner, "800.00", "2026-11-02")
    refused = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "pay_from": "1100", "date": "2026-11-20"},
                       owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "future_date"), refused


@pytest.fixture
def euro(books):
    eng, owner = books
    for rate, day in (("1.10", "2026-11-01"), ("1.20", "2026-11-10")):
        _play(eng, owner, "set_exchange_rate", {"currency": "EUR", "rate": rate, "date": day})
    return eng, owner, _bill(eng, owner, "1800.00", "2026-11-02", currency="EUR")


def test_no_amount_with_bills_only_in_another_currency_asks_and_names_it(euro):
    eng, owner, number = euro
    refused = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "pay_from": "1100"}, owner)
    assert (refused["kind"], refused["code"], refused["field"]) == ("refusal", "amount_missing", "amount"), refused
    assert refused["text"] == (f"How much was paid to {SUPPLIER}? No bill of theirs can take a payment in USD on "
                               "2026-11-15; the bills that can are in EUR.")
    assert refused["choices"] == []
    refused = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "pay_from": "1100", "currency": "EUR"}, owner)
    assert refused["text"] == f"How much was paid to {SUPPLIER}? {number} is open with 1,800.00 EUR."
    assert refused["choices"] == [{"label": "All of it: 1,800.00 EUR",
                                   "fields": {"amount": "1800.00", "bills": [number]}}]


def test_a_payment_in_another_currency_compares_in_that_currency(euro):
    eng, owner, number = euro
    fields = {"supplier": SUPPLIER, "pay_from": "1100", "currency": "EUR"}
    card = door.act(eng, "pay_supplier", {**fields, "amount": "180.00"}, owner)
    assert card["kind"] == "card", card
    assert _small(card) == []
    card = door.act(eng, "pay_supplier", {**fields, "amount": "150.00"}, owner)
    assert card["kind"] == "card", card
    assert _small(card) == [f"This pays 150.00 EUR of the 1,800.00 EUR that is open on {number}. "
                            "1,650.00 EUR stays open."]
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"


def test_no_amount_with_a_named_bill_on_hold_refuses_at_once(books):
    eng, owner = books
    held = _bill(eng, owner, "500.00", "2026-11-02")
    others = [_bill(eng, owner, "700.00", "2026-11-03"), _bill(eng, owner, "650.00", "2026-11-04")]
    _play(eng, owner, "hold_bill", {"bill": held})
    fields = {"supplier": SUPPLIER, "pay_from": "1100", "bills": [held, *others]}
    refused = door.act(eng, "pay_supplier", fields, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "bills_on_hold"), refused
    assert refused["text"] == f"{held}: on hold. Release it first."
    assert refused["choices"] == []
    # every amount is refused with the same words
    paid = door.act(eng, "pay_supplier", {**fields, "amount": "100.00"}, owner)
    assert (paid["code"], paid["text"]) == (refused["code"], refused["text"])


def test_no_amount_with_named_bills_in_two_currencies_refuses_at_once(euro):
    eng, owner, number = euro
    home = _bill(eng, owner, "500.00", "2026-11-03")
    fields = {"supplier": SUPPLIER, "pay_from": "1100", "bills": [home, number]}
    for sent, code, text in ((None, "currency_mixed", "Pay bills in one currency at a time."),
                             ("EUR", "currency_mismatch", f"{home} is in USD; this payment is in EUR.")):
        ask = {**fields, **({"currency": sent} if sent else {})}
        refused = door.act(eng, "pay_supplier", ask, owner)
        assert (refused["kind"], refused["code"], refused["text"]) == ("refusal", code, text), refused
        assert refused["choices"] == []
        paid = door.act(eng, "pay_supplier", {**ask, "amount": "100.00"}, owner)
        assert (paid["code"], paid["text"]) == (code, text)


def test_no_amount_with_bills_in_two_currencies_names_both_and_each_choice_its_currency(euro):
    eng, owner, _ = euro
    first = _bill(eng, owner, "500.00", "2026-11-03")
    _bill(eng, owner, "700.00", "2026-11-04")
    refused = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "pay_from": "1100"}, owner)
    assert (refused["kind"], refused["code"], refused["field"]) == ("refusal", "amount_missing", "amount"), refused
    assert refused["text"] == (f"How much was paid to {SUPPLIER}? 2 bills are open, 1,200.00 USD in all. "
                               f"The oldest is {first} with 500.00. Bills in EUR are open too; pay them in a "
                               "payment of their own.")
    assert refused["choices"] == [
        {"label": f"The oldest: {first}, 500.00 USD",
         "fields": {"amount": "500.00", "bills": [first], "currency": "USD"}},
        {"label": "All of it: 1,200.00 USD", "fields": {"amount": "1200.00", "currency": "USD"}}]
    for choice in refused["choices"]:
        card = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "pay_from": "1100", **choice["fields"]}, owner)
        assert card["kind"] == "card", card


def test_no_amount_with_a_bill_on_hold_in_another_currency_no_choice_needs_a_currency(euro):
    eng, owner, number = euro
    _play(eng, owner, "hold_bill", {"bill": number})
    first = _bill(eng, owner, "400.00", "2026-11-03")
    _bill(eng, owner, "650.00", "2026-11-04")
    fields = {"supplier": SUPPLIER, "pay_from": "1100"}
    refused = door.act(eng, "pay_supplier", fields, owner)
    assert (refused["kind"], refused["code"], refused["field"]) == ("refusal", "amount_missing", "amount"), refused
    assert refused["text"] == (f"How much was paid to {SUPPLIER}? 2 bills are open, 1,050.00 USD in all. "
                               f"The oldest is {first} with 400.00.")
    # the bill on hold in EUR does not make the check of the payment refuse, so no choice names a currency
    assert refused["choices"] == [
        {"label": f"The oldest: {first}, 400.00 USD", "fields": {"amount": "400.00", "bills": [first]}},
        {"label": "All of it: 1,050.00 USD", "fields": {"amount": "1050.00"}}]
    # each choice the question offers makes a card, alone and over the request's fields, and is approved
    for choice in refused["choices"]:
        card = door.act(eng, "pay_supplier", {**fields, **choice["fields"]}, owner)
        assert card["kind"] == "card", card
        alone = door.act(eng, "pay_supplier", dict(choice["fields"], supplier=SUPPLIER), owner)
        assert alone["kind"] == "card", alone
    card = door.act(eng, "pay_supplier", {**fields, **refused["choices"][1]["fields"]}, owner)
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"


def test_no_amount_with_every_bill_on_hold_lists_the_later_ones_too(books):
    eng, owner = books
    first = _bill(eng, owner, "800.00", "2026-11-02")
    later = _bill(eng, owner, "300.00", "2026-11-10")
    for number in (first, later):
        _play(eng, owner, "hold_bill", {"bill": number})
    fields = {"supplier": SUPPLIER, "pay_from": "1100", "date": "2026-11-05"}
    refused = door.act(eng, "pay_supplier", fields, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "bills_on_hold"), refused
    assert refused["text"] == f"Every open bill of {SUPPLIER} is on hold: {first}, {later}. Release one first."
    paid = door.act(eng, "pay_supplier", {**fields, "amount": "100.00"}, owner)
    assert (paid["code"], paid["text"]) == (refused["code"], refused["text"])
